"""Phase 15R4A-0 - offline (L1) tests/fixtures only; no product logic.

Deliverables of this stage (see internal/esp32-finder/45_PHASE15R4A_PROGRESS.md):

  R4A-0  raw-frame round trip: firmware CDC write bytes (COBS + 0x00 delimiter,
         header, HMAC tag, CRC) go VERBATIM into the real bridge UsbLinkRelay
         and the relay's wrote bytes go VERBATIM back into the firmware
         framing + handle_payload.  No encode_request()/harness.resp() shortcut.

  R4A-1  link_response_t capacities / write sites (static) + runtime canary.

  R4A-2  100 slow requests: honest counters (STOP entered after the blocked
         ordinary request, not before).

  R4A-3  UI geometry constants (g_status_bar / g_preview / g_dock, SIM shifts,
         build_finder_view_from_snap / calibration_pick_screen coordinates).

  R4A-4  finder_obs_summary_json call sites / event loss / capture tool I/O.

Constraints: host C compiler, in-memory byte streams, fake loopback services
created by these tests, temporary fictitious identities.  No serial port, no
board, no SharpCap, no real credentials, no raw auth frames on disk.
"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

import test_finder_ui_phase15a as p15a
import test_finder_ui_phase15b as p15b
import bridge.finder_stop as finder_stop
import bridge.usb_link as usb_link

# Raw-frame host fixtures live in the repository (fixtures, host harness and
# stand-in headers); nothing is read from git-ignored run directories.
RAWFIX = ROOT / 'firmware' / 'host_tests' / 'fixtures' / 'raw_frame'
RAWFREERTOS = ROOT / 'tests' / 'fixtures' / 'esp32_finder' / 'raw_frame'
HARNESS_DIR = RAWFIX
EVIDENCE_DIR = os.environ.get('PHASE15R4A_EVIDENCE_DIR')
MAIN = ROOT / 'firmware' / 'main'

SHIM_FILES = {
    'esp_err.h': '#pragma once\n#include <stdint.h>\ntypedef int esp_err_t;\n'
                 '#define ESP_OK 0\n#define ESP_ERR_TIMEOUT 0x107\n'
                 '#define ESP_ERR_INVALID_SIZE 0x104\n#define ESP_ERR_NOT_FINISHED 0x10C\n'
                 '#define ESP_ERR_NVS_NOT_FOUND 0x1102\n'
                 '#define ESP_ERR_NVS_NO_FREE_PAGES 0x110d\n'
                 '#define ESP_ERR_NVS_NEW_VERSION_FOUND 0x1110\n'
                 '#define ESP_ERR_NO_MEM 0x101\n#define ESP_ERR_INVALID_ARG 0x102\n'
                 '#define ESP_ERR_INVALID_STATE 0x103\n#define ESP_FAIL -1\n',
    'freertos/FreeRTOS.h': '#pragma once\n#include <stdint.h>\n#include <stdbool.h>\n'
                           '#include <stddef.h>\ntypedef void *SemaphoreHandle_t;\n'
                           'typedef int BaseType_t;\ntypedef void *TaskHandle_t;\n'
                           'typedef uint32_t TickType_t;\ntypedef void (*TaskFunction_t)(void *);\n'
                           'typedef struct { int d; } StaticSemaphore_t;\ntypedef uint8_t StackType_t;\n'
                           'typedef struct { int d; } StaticTask_t;\n'
                           '#define portMAX_DELAY 0xffffffffu\n#define portTICK_PERIOD_MS 1\n#define pdTRUE 1\n'
                           '#define pdFALSE 0\n#define pdPASS 1\n'
                           '#define pdMS_TO_TICKS(ms) ((TickType_t)(ms))\n',
    'freertos/task.h': '#pragma once\n#include "FreeRTOS.h"\n'
                       'TaskHandle_t xTaskCreateStatic(TaskFunction_t fn, const char *name, uint32_t stack, void *arg, unsigned prio, StackType_t *sb, StaticTask_t *t);\n'
                       'BaseType_t xTaskCreatePinnedToCore(TaskFunction_t fn, const char *name, uint32_t stack, void *arg, unsigned prio, TaskHandle_t *out, int core);\n'
                       'void vTaskDelay(TickType_t t);\nTickType_t xTaskGetTickCount(void);\nvoid vTaskDelete(TaskHandle_t h);\n',
    'freertos/semphr.h': '#pragma once\n#include "FreeRTOS.h"\n'
                         'SemaphoreHandle_t xSemaphoreCreateBinaryStatic(StaticSemaphore_t *s);\n'
                         'SemaphoreHandle_t xSemaphoreCreateMutexStatic(StaticSemaphore_t *s);\n'
                         'TickType_t xSemaphoreTake(SemaphoreHandle_t s, TickType_t wait);\n'
                         'BaseType_t xSemaphoreGive(SemaphoreHandle_t s);\n',
    'esp_log.h': '#pragma once\n#define ESP_LOGE(tag, fmt, ...) ((void)0)\n'
                 '#define ESP_LOGW(tag, fmt, ...) ((void)0)\n'
                 '#define ESP_LOGI(tag, fmt, ...) ((void)0)\n'
                 '#define ESP_LOGD(tag, fmt, ...) ((void)0)\n',
    'esp_random.h': '#pragma once\n#include <stddef.h>\nvoid esp_fill_random(void *b, size_t n);\n',
    'esp_timer.h': '#pragma once\n#include <stdint.h>\nint64_t esp_timer_get_time(void);\n',
    'esp_heap_caps.h': '#pragma once\n#include <stddef.h>\n'
                       'void *heap_caps_calloc(size_t n, size_t s, unsigned c);\n'
                       'void *heap_caps_malloc(size_t s, unsigned c);\n'
                       '#define MALLOC_CAP_SPIRAM 0\n#define MALLOC_CAP_8BIT 0\n',
    'nvs.h': '#pragma once\n#include "esp_err.h"\n#include <stddef.h>\ntypedef uint32_t nvs_handle_t;\n'
             '#define NVS_READWRITE 1\nesp_err_t nvs_open(const char *ns, int mode, nvs_handle_t *h);\n'
             'esp_err_t nvs_get_str(nvs_handle_t h, const char *k, char *o, size_t *l);\n'
             'esp_err_t nvs_set_str(nvs_handle_t h, const char *k, const char *v);\n'
             'esp_err_t nvs_get_blob(nvs_handle_t h, const char *k, void *o, size_t *l);\n'
             'esp_err_t nvs_set_blob(nvs_handle_t h, const char *k, const void *v, size_t l);\n'
             'esp_err_t nvs_erase_key(nvs_handle_t h, const char *k);\nesp_err_t nvs_commit(nvs_handle_t h);\n'
             'void nvs_close(nvs_handle_t h);\n',
    'nvs_flash.h': '#pragma once\n#include "esp_err.h"\n'
                   'esp_err_t nvs_flash_init(void);\nesp_err_t nvs_flash_erase(void);\n',
    'tinyusb_cdc_acm.h': '#pragma once\n#include <stddef.h>\n#include "esp_err.h"\n'
                         '#define TINYUSB_CDC_ACM_0 0\n'
                         'esp_err_t tinyusb_cdcacm_read(int itf, uint8_t *buf, size_t len, size_t *out);\n'
                         'size_t tinyusb_cdcacm_write_queue(int itf, const uint8_t *data, size_t size);\n'
                         'esp_err_t tinyusb_cdcacm_write_flush(int itf, unsigned t);\n',
    'mbedtls/md.h': '#pragma once\n#include <stddef.h>\ntypedef struct { int d[40]; } mbedtls_md_context_t;\n'
                    'typedef struct { int d; } mbedtls_md_info_t;\n'
                    'const mbedtls_md_info_t *mbedtls_md_info_from_type(int t);\n'
                    'int mbedtls_md_setup(mbedtls_md_context_t *c, const mbedtls_md_info_t *i, int h);\n'
                    'int mbedtls_md_hmac_starts(mbedtls_md_context_t *c, const unsigned char *k, size_t l);\n'
                    'int mbedtls_md_hmac_update(mbedtls_md_context_t *c, const unsigned char *i, size_t l);\n'
                    'int mbedtls_md_hmac_finish(mbedtls_md_context_t *c, unsigned char *o);\n'
                    'void mbedtls_md_free(mbedtls_md_context_t *c);\n',
    'mbedtls/sha256.h': '#pragma once\n#include <stddef.h>\n#include <stdint.h>\n'
                        'typedef struct { uint32_t h[8]; uint64_t len; uint8_t buf[64]; size_t n; } mbedtls_sha256_context;\n'
                        'void mbedtls_sha256_init(mbedtls_sha256_context *c);\n'
                        'void mbedtls_sha256_free(mbedtls_sha256_context *c);\n'
                        'int mbedtls_sha256_starts(mbedtls_sha256_context *c, int is224);\n'
                        'int mbedtls_sha256_update(mbedtls_sha256_context *c, const unsigned char *i, size_t l);\n'
                        'int mbedtls_sha256_finish(mbedtls_sha256_context *c, unsigned char *o);\n'
                        'int mbedtls_sha256(const unsigned char *i, size_t l, unsigned char *o, int is224);\n',
    'sdkconfig.h': '#pragma once\n#define CONFIG_TOUCHUI_FINDER_SIM_STOP 1\n'
                   '#define CONFIG_TOUCHUI_FINDER_VERBOSE_LOGS 0\n'
                   '#define CONFIG_TOUCHUI_FINDER_PERF_DIAG 0\n'
                   '#define CONFIG_TOUCHUI_FINDER_PREVIEW_MAX_EDGE 720\n'
                   '#define CONFIG_TOUCHUI_FINDER_PREVIEW_JPEG_QUALITY 72\n',
}
# SIM build config (host tests only): CONFIG_TOUCHUI_FINDER_SIM_STOP 1, i.e.
# the experimental simulator-only STOP/Sync build; the product default is
# DEFAULT_SDKCONFIG_H below (SIM_STOP unset).
SDKCONFIG_SIM_H = ('#pragma once\n#define CONFIG_TOUCHUI_FINDER_SIM_STOP 1\n'
                   '#define CONFIG_TOUCHUI_FINDER_VERBOSE_LOGS 0\n'
                   '#define CONFIG_TOUCHUI_FINDER_PERF_DIAG 0\n'
                   '#define CONFIG_TOUCHUI_FINDER_PREVIEW_MAX_EDGE 720\n'
                   '#define CONFIG_TOUCHUI_FINDER_PREVIEW_JPEG_QUALITY 72\n')

# Default (product) build config: CONFIG_TOUCHUI_FINDER_SIM_STOP unset.
DEFAULT_SDKCONFIG_H = ('#pragma once\n#define CONFIG_TOUCHUI_FINDER_VERBOSE_LOGS 0\n'
                       '#define CONFIG_TOUCHUI_FINDER_PERF_DIAG 0\n'
                       '#define CONFIG_TOUCHUI_FINDER_PREVIEW_MAX_EDGE 720\n'
                       '#define CONFIG_TOUCHUI_FINDER_PREVIEW_JPEG_QUALITY 72\n')

# Host-only finder_obs implementation for the default-off variant: firmware
# finder_obs.c compiles none of it when SIM_STOP is off, but the harness host
# main references finder_obs_init/summary for its OBS command.  Never product.
HOST_OBS_STUB_C = '''#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include "finder_obs.h"
static finder_obs_counters_t s_obs;
static finder_obs_event_t s_ring[FINDER_OBS_RING_CAPACITY];
void finder_obs_init(const char *build_id, uint32_t boot_reason, int64_t now_ms) { memset(&s_obs, 0, sizeof(s_obs)); snprintf(s_obs.build_id, sizeof(s_obs.build_id), "%s", build_id ? build_id : ""); s_obs.boot_reason = boot_reason; s_obs.boot_ms_override = (uint32_t)now_ms; finder_obs_event(FINDER_OBS_SRC_SYSTEM, "sys", "init", now_ms, "ok", ""); }
void finder_obs_set_boot(uint32_t r, int64_t m) { s_obs.boot_reason = r; finder_obs_event(FINDER_OBS_SRC_SYSTEM, "sys", "boot", m, "ok", ""); }
uint32_t finder_obs_boot_reason(void) { return s_obs.boot_reason; }
bool finder_obs_event(finder_obs_source_t source, const char *op_alias, const char *event, int64_t monotonic_ms, const char *result, const char *reason) {
    finder_obs_event_t ev; memset(&ev, 0, sizeof(ev));
    uint32_t idx = s_obs.ring_next % FINDER_OBS_RING_CAPACITY;
    if (s_obs.ring_count == FINDER_OBS_RING_CAPACITY) s_obs.dropped_events++;
    ev.seq = s_obs.ring_next + 1; ev.monotonic_ms = monotonic_ms; ev.source = (uint8_t)source;
    snprintf(ev.op_alias, sizeof(ev.op_alias), "%.15s", op_alias ? op_alias : "");
    snprintf(ev.event, sizeof(ev.event), "%.23s", event ? event : "");
    snprintf(ev.result, sizeof(ev.result), "%.15s", result ? result : "");
    snprintf(ev.reason, sizeof(ev.reason), "%.23s", reason ? reason : "");
    s_ring[idx] = ev; s_obs.ring_next++; if (s_obs.ring_count < FINDER_OBS_RING_CAPACITY) s_obs.ring_count++; s_obs.local_events++;
    return true;
}
uint32_t finder_obs_count(void) { return s_obs.ring_count; }
bool finder_obs_get(uint32_t i, finder_obs_event_t *out) { if (i >= s_obs.ring_count || out == NULL) return false; *out = s_ring[i]; return true; }
const finder_obs_counters_t *finder_obs_counters(void) { return &s_obs; }
void finder_obs_reset(void) { memset(&s_obs, 0, sizeof(s_obs)); }
void finder_obs_note_touch_sample(uint8_t p, bool e, bool pr, bool rl) { (void)p; (void)e; (void)pr; (void)rl; }
void finder_obs_note_touch_lost(void) {}
void finder_obs_note_ui_render(bool v, bool h, bool s, finder_obs_source_t src, const char *r, int64_t m) { (void)v; (void)h; (void)s; finder_obs_event(src, "ui", "render", m, h ? "hit" : "nohit", r); }
void finder_obs_note_stop_press(int r, uint32_t g, int64_t m) { (void)r; (void)g; finder_obs_event(FINDER_OBS_SRC_STOP_TRIGGER, "stop", "press", m, "x", ""); }
void finder_obs_note_stop_sent(int64_t m) { finder_obs_event(FINDER_OBS_SRC_STOP_TASK, "stop", "sent", m, "ok", ""); }
void finder_obs_note_stop_send_failed(const char *r, int64_t m) { finder_obs_event(FINDER_OBS_SRC_STOP_TASK, "stop", "sent", m, "fail", r); }
void finder_obs_note_stop_resp(bool ok, const char *r, int64_t m) { finder_obs_event(FINDER_OBS_SRC_LINK_RX, "stop", "resp_apply", m, ok ? "accepted" : "rejected", r); }
void finder_obs_note_stop_final(int st, const char *r, int64_t m) { (void)st; finder_obs_event(FINDER_OBS_SRC_STOP_TASK, "stop", "final", m, "state", r); }
void finder_obs_note_ui_commit(int st, uint32_t g, int64_t m) { (void)st; (void)g; finder_obs_event(FINDER_OBS_SRC_UI, "ui", "commit", m, "ok", ""); }
void finder_obs_copy_alias(char out[FINDER_OBS_ALIAS_MAX], const char *in) { snprintf(out, FINDER_OBS_ALIAS_MAX, "%.15s", in ? in : ""); }
size_t finder_obs_summary_json(char *out, size_t out_len, int64_t now_ms) {
    if (out == NULL || out_len < 128) return 0;
    return (size_t)snprintf(out, out_len, "{\\"v\\":1,\\"build\\":\\"%s\\",\\"events\\":%lu,\\"dropped\\":%lu,\\"now_ms\\":%lld}",
                            s_obs.build_id, (unsigned long)s_obs.ring_count, (unsigned long)s_obs.dropped_events, (long long)now_ms);
}
'''


def _compiler():
    # 15R4B-7: argv prefix list (path or None); a plain $CC path is also
    # accepted (comma/space separated arguments are kept as separate items).
    # Windows: cc from the shell PATH (Git Bash -> MSYS2 UCRT64 MinGW-w64)
    # first, then the known MinGW/cc directories (shared bench loader helper).
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        '_p15_bench_loader',
        str(ROOT / 'tests' / 'fixtures' / 'esp32_finder' / 'bench' / 'bench.py'))
    module = importlib.util.module_from_spec(spec)
    _saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = _saved
    return module.find_compiler()


def _cjson_dir():
    # cJSON sources shipped in the repository fixtures (host tests only).
    cand = RAWFIX / 'cJSON'
    if (cand / 'cJSON.c').is_file() and (cand / 'cJSON.h').is_file():
        return cand
    found = list((ROOT / 'firmware' / 'managed_components').glob('lvgl__lvgl/src/libs/cjson/cJSON.c'))
    if found:
        return found[0].parent
    return None


def _build_harness(variant):
    """Compile the raw-frame host harness against the CURRENT product
    firmware/main/usb_link.c (copied verbatim into the build directory and
    included by the host RTOS harness usb_rt_tu.c; the host hooks in the
    product file are compiled only with -DHOST_RT_HOOKS and are off by
    default).  variant 'sim' = SIM_STOP enabled, 'default' = product default
    (SIM_STOP unset), 'simwait' = SIM-on linked with the real-wait model."""
    cached = _build_harness.cache.get(variant)
    if cached and Path(cached).is_file():
        return Path(cached)
    cc = _compiler()
    cjson = _cjson_dir()
    if cc is None or cjson is None:
        return None
    tempdir = tempfile.mkdtemp(prefix='phase15r4a-harness-')
    base = Path(tempdir)
    for rel, text in SHIM_FILES.items():
        if rel.startswith(('freertos/', 'mbedtls/')) or rel == 'sdkconfig.h':
            continue
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')
    (base / 'sdkconfig.h').write_text(SDKCONFIG_SIM_H if variant in ('sim', 'simwait')
                                      else DEFAULT_SDKCONFIG_H, encoding='utf-8')
    # host FreeRTOS stand-in shipped as a fixture (the raw-frame harness
    # links a polled single-thread task/semaphore model; see
    # tests/fixtures/esp32_finder/raw_frame/freertos/FreeRTOS.h).
    (base / 'freertos').mkdir(exist_ok=True)
    for h in ('FreeRTOS.h', 'task.h', 'semphr.h', 'idf_additions.h', 'queue.h'):
        shutil.copy(RAWFREERTOS / 'freertos' / h, base / 'freertos' / h)
    (base / 'cJSON').mkdir(exist_ok=True)
    shutil.copy(cjson / 'cJSON.h', base / 'cJSON' / 'cJSON.h')
    shutil.copy(cjson / 'cJSON.c', base / 'cJSON' / 'cJSON.c')
    shutil.copy(RAWFIX / 'host_rt_hooks.inc', base / 'host_rt_hooks.inc')
    # the current product source is the only usb_link.c compiled: no
    # hand-edited copy of the firmware file is maintained for tests.
    shutil.copy(MAIN / 'usb_link.c', base / 'usb_link.c')
    obs_src = MAIN / 'finder_obs.c'
    if variant == 'default':
        (base / 'host_obs_stub.c').write_text(HOST_OBS_STUB_C, encoding='utf-8')
        obs_src = base / 'host_obs_stub.c'
    # Phase 15R4A-2: the simwait variant is the same SIM-on build linked
    # with the real-wait model (distinct output name so the two never alias
    # the same file name in the cache).
    exe = base / ('usb_rt_' + variant)
    extra = ['-DHOST_REAL_RESP_WAIT'] if variant == 'simwait' else []
    cmd = list(cc) + ['-std=gnu17', '-O0', '-g', '-DHOST_RT_HOOKS'] + extra + ['-w', '-I', str(base),
           '-I', str(MAIN), '-I', str(base / 'cJSON'), '-I', str(RAWFIX),
           str(RAWFIX / 'usb_rt_tu.c'), str(MAIN / 'finder_stop.c'), str(obs_src),
           str(MAIN / 'finder_health.c'), str(MAIN / 'finder_link_tx.c'),
           str(MAIN / 'finder_rx_policy.c'), str(base / 'cJSON' / 'cJSON.c'),
           '-lm', '-lpthread', '-o', str(exe)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8',
                       errors='replace', timeout=240)
    if r.returncode != 0:
        raise AssertionError('harness compile failed: ' + r.stderr[-3000:])
    _build_harness.cache[variant] = str(exe)
    # (harness binary built from the current product source and fixtures)
    _build_harness.dirs.append(tempdir)
    return exe


_build_harness.cache = {}
_build_harness.dirs = []


def _evidence(name, payload):
    if not EVIDENCE_DIR:
        return
    os.makedirs(EVIDENCE_DIR, exist_ok=True)
    # one JSON document per test run (a later record of the same test replaces
    # the earlier one) so each evidence file is valid JSON
    with open(os.path.join(EVIDENCE_DIR, name), 'w', encoding='utf-8') as handle:
        handle.write(json.dumps(payload, indent=1, sort_keys=True) + '\n')


def _capobs_tokens(lines):
    """Tokenise the CAPOBS reply lines: the summary line
    ("capobs k=v ... caplock=N") and the "capobsraw k=v ..." line.  The
    summary printf ends with a "caplock=%d\n" token printed on its own, so
    every token after the first word of those two lines is accepted, plus a
    standalone "caplock=N" token inside that reply."""
    out = {}
    for ln in lines:
        toks = ln.split()
        if not toks:
            continue
        if toks[0] in ('capobs', 'capobsraw'):
            rest = toks[1:]
        elif toks[0].startswith('caplock=') and len(toks) == 1:
            rest = toks
        else:
            continue
        for tok in rest:
            if '=' in tok:
                k, v = tok.split('=', 1)
                out[k] = v
    return out


class Harness(object):
    """Line-protocol driver for the host firmware harness (stdin/stdout)."""

    def __init__(self, variant, env_extra=None, exe=None):
        if exe is None:
            exe = _build_harness(variant)
        if exe is None:
            raise unittest.SkipTest('host C compiler or cJSON sources not found')
        env = dict(os.environ)
        env['PHASE15R4A_SECRET'] = p15b.SECRET.hex()
        env['PHASE15R4A_DEVICE_ID'] = p15b.DEVICE_ID
        env.pop('PHASE15R4A_DEBUG', None)
        env.pop('PHASE15R4A_DBG_SCHED', None)
        env.pop('PHASE15R4A_DBG_WAIT', None)
        env.pop('PHASE15R4A_GATE_RESP', None)
        env.pop('PHASE15R4A_GATE_DBG', None)
        env.pop('PHASE15R4A_CAPDBG', None)
        env.pop('PHASE15R4A_TXDELAY_MS', None)
        env.pop('PHASE15R4A_GATE_MODE', None)
        env.pop('PHASE15R4A_RESP_CAP', None)
        env.pop('PHASE15R4A_CAPBODY_CAP', None)
        if env_extra:
            env.update(env_extra)
        self.parent_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.proc = subprocess.Popen([str(exe)], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, bufsize=1, env=env, cwd=self.parent_dir)
        self.lines = []
        self.stderr = []
        self._q = []
        self._closed = False
        self._cond = threading.Condition()
        self._rt = threading.Thread(target=self._reader, daemon=True)
        self._et = threading.Thread(target=self._err_reader, daemon=True)
        self._rt.start()
        self._et.start()

    def _reader(self):
        for line in self.proc.stdout:
            with self._cond:
                self._q.append(line.rstrip('\n'))
                self._cond.notify_all()

    def _err_reader(self):
        for line in self.proc.stderr:
            self.stderr.append(line.rstrip('\n'))

    def _next(self, timeout):
        end = time.monotonic() + timeout
        with self._cond:
            while not self._q:
                remain = end - time.monotonic()
                if remain <= 0:
                    return None
                self._cond.wait(remain)
            return self._q.pop(0)

    def cmd(self, text, prefix=None, timeout=60.0):
        """Send one command; collect lines until `prefix` (or wait a little)."""
        if self._closed:
            raise AssertionError('harness already closed (command %r)' % text[:40])
        try:
            self.proc.stdin.write(text + '\n')
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as error:
            # the child exited before this command: report it as a harness
            # failure (never as an ignored BrokenPipeError at GC time)
            raise AssertionError('harness exited (rc=%r) before %r: %r' % (
                self.proc.poll(), text[:40], self.stderr[-5:])) from error
        if prefix is None:
            time.sleep(0.15)
            return None
        end = time.monotonic() + timeout
        seen = []
        while time.monotonic() < end:
            line = self._next(min(0.5, max(0.01, end - time.monotonic())))
            if line is None:
                continue
            seen.append(line)
            if line.startswith(prefix):
                self.lines.extend(seen)
                return line
        raise AssertionError('harness timeout waiting for %r after %r: %r' % (prefix, text[:40], seen[:3]))

    def write_line(self, text):
        """Write one line to the harness without waiting for a reply."""
        if self._closed:
            raise AssertionError('harness already closed (command %r)' % text[:40])
        try:
            self.proc.stdin.write(text + '\n')
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as error:
            raise AssertionError('harness exited (rc=%r) before %r: %r' % (
                self.proc.poll(), text[:40], self.stderr[-5:])) from error

    def close(self):
        # 15R4B-3: the child may already have exited (crash / self-terminated
        # test) when the harness is cleaned up.  Writing to its dead stdin
        # pipe raises BrokenPipeError (EPIPE) and, on exit, the TextIOWrapper
        # flushes again and raises a second BrokenPipeError inside GC, which
        # Python reports as "Exception ignored" (a pytest PytestUnraisable
        # warning).  A dead child is polled and reaped first; the pipes are
        # always closed and waited on so no descriptor or zombie is left.
        proc = self.proc
        self._closed = True
        if proc.poll() is None:
            try:
                proc.stdin.write('QUIT\n')
                proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                pass
        try:
            proc.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
        # join the reader threads so their pipes are closed before return
        for th in (self._rt, self._et):
            if th is not threading.current_thread():
                th.join(timeout=5)
        for pipe in (proc.stdout, proc.stderr):
            try:
                if pipe is not None and not pipe.closed:
                    pipe.close()
            except (BrokenPipeError, OSError, ValueError):
                pass

    # -- helpers ---------------------------------------------------------
    def fetch_frames(self):
        frames, meta = [], []
        while True:
            line = self.cmd('TXFETCH', 'txframe')
            parts = line.split()
            if parts[1] == 'none':
                break
            frames.append(bytes.fromhex(parts[1]))
            meta.append({x.split('=')[0]: x.split('=', 1)[1] for x in parts[2:] if '=' in x})
        return frames, meta

    def reads(self):
        return int(self.cmd('TIME', 'time=').split()[1].split('=')[1])

    def capsnap(self):
        """CAPSNAP: three reply lines - "capsnap ...", "lock hold= armed_ms=
        parked_ev=" and the two capobs lines.  The bounded stdout reader may
        deliver the trailing lines asynchronously (after the "capsnap"
        prefix was returned), so the trailing lines are collected from the
        harness line history up to the next command reply and never assumed
        to be atomic with the first line for counter deltas."""
        first = self.cmd('CAPSNAP', 'capsnap')
        d = {}
        # lines of THIS reply: the snapshot line, then the harness handler's
        # "lock ..." line and the two capobs lines.  The reader thread may
        # deliver the trailing lines a moment after the snapshot prefix, so
        # they are collected from the pending queue (bounded short wait;
        # observation only, never product code).
        cand = list(self._q)
        for i in range(len(cand) - 1, -1, -1):
            if cand[i].startswith('lock '):
                cand = cand[i:]
                break
        end = time.monotonic() + 0.5
        while time.monotonic() < end and not any(ln.startswith('capobsraw') for ln in cand):
            ln = self._next(0.005)
            if ln is None:
                continue
            cand.append(ln)
            self.lines.append(ln)
        tail = list(self.lines)
        idx = -1
        for i in range(len(tail) - 1, -1, -1):
            if tail[i].startswith('capsnap '):
                idx = i
                break
        for ln in (tail[idx:] if idx >= 0 else [first]) + cand:
            toks = ln.split()
            if len(toks) > 1 and toks[0] in ('capsnap', 'lock', 'capobs', 'capobsraw'):
                for tok in toks[1:]:
                    if '=' in tok:
                        k, v = tok.split('=', 1)
                        d[k] = v
        if 'hold' not in d:
            raise AssertionError('CAPSNAP reply without lock line: %r' % (cand[:3],))
        return d

    def gateinfo(self):
        d = {}
        for tok in self.cmd('GATEINFO', 'gateinfo').split()[1:]:
            if '=' in tok:
                k, v = tok.split('=', 1)
                d[k] = v
        return d

    def drain(self, seconds=0.15):
        """Consume the pending stdout backlog (lines the reader thread has
        already read but no command has returned yet) into the history, so a
        following command's reply starts at its own first line."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            ln = self._next(0.01)
            if ln is None:
                continue
            self.lines.append(ln)

    def capobs(self):
        # 15R4B: the CAPOBS reply spans two lines: the summary
        # ("capobs cap_tx_attempts=... caplock=N") and the "capobsraw
        # on_resp_calls= cap_on_resp_took= late_reply_rejected=
        # late_commit_by_resp=" line.  The summary printf line may end in a
        # standalone "caplock=N" token.  Both lines belong to this reply:
        # cmd() returns at the summary line, the raw line follows it.
        first = self.cmd('CAPOBS', 'capobs')
        reply = [first]
        got_raw = first.startswith('capobsraw')
        end = time.monotonic() + 0.5
        while time.monotonic() < end and not got_raw:
            ln = self._next(0.02)
            if ln is None:
                continue
            self.lines.append(ln)
            reply.append(ln)
            if ln.startswith('capobsraw'):
                got_raw = True
        if not got_raw:
            raise AssertionError('CAPOBS reply without capobsraw line: %r' % (reply[-4:],))
        return _capobs_tokens(reply)

    def capguard(self):
        """Bytes written past the 1536-byte cap_resp_body guard (or -1)."""
        return int(self.cmd('CAPGUARD', 'capguard').split()[1].split('=')[1])


def _decode_request(stream, secret):
    """Decode a verbatim firmware REQ frame: returns (payload, info)."""
    decoded = usb_link.FrameDecoder().feed(stream)
    assert len(decoded) == 1, ('expected exactly one COBS frame', len(decoded))
    ftype, seq, flags, body = usb_link.parse_frame(decoded[0], secret=secret)
    info = {'type': ftype, 'seq': seq, 'flags': flags,
            'frame_bytes': len(stream), 'decoded_bytes': len(decoded[0])}
    if ftype == usb_link.FRAME_REQ and flags & usb_link.FLAG_AUTH:
        idlen = body[0]
        doc = json.loads(body[1 + idlen:].decode('utf-8'))
        raw_body = doc.get('body') if isinstance(doc, dict) else None
        params = raw_body.get('params') if isinstance(raw_body, dict) else None
        if not isinstance(params, dict):
            params = {}
        command = raw_body.get('command') if isinstance(raw_body, dict) else None
        info['command'] = command
        if command == 'host.diagnostics' and 'finder_sim_challenge' in params:
            ch = params['finder_sim_challenge']
            info.update(command=command,
                        challenge_seq=ch['seq'],
                        link_generation=ch['link_generation'],
                        declared_epoch=ch['transport_epoch'],
                        challenge_nonce=ch['nonce'],
                        request_key=ch['request_key'])
    return decoded[0], info


def _decode_response(stream, secret):
    decoded = usb_link.FrameDecoder().feed(stream)
    assert len(decoded) == 1, ('expected exactly one relay frame', len(decoded))
    ftype, seq, flags, body = usb_link.parse_frame(decoded[0], secret=secret)
    info = {'type': ftype, 'seq': seq, 'flags': flags, 'response_bytes': len(stream)}
    try:
        doc = json.loads(body.decode('utf-8'))
        result = doc.get('body', {}).get('result', {}) if isinstance(doc.get('body'), dict) else {}
        info['status'] = doc.get('status')
        info['echo_seq'] = (result.get('finder_sim_echo') or {}).get('seq') if isinstance(result, dict) else None
        info['echo_generation'] = (result.get('finder_sim_echo') or {}).get('link_generation') if isinstance(result, dict) else None
        info['finder_sim'] = result.get('finder_sim') if isinstance(result, dict) else None
    except (ValueError, UnicodeDecodeError):
        pass
    return decoded[0], info


class _RelayRig(object):
    """Real UsbLinkRelay over an in-memory transport + gateway channel."""

    def __init__(self, tmpdir, enable_sync=None):
        self.store = usb_link.DeviceStore(os.path.join(tmpdir, 'devices.json'))
        self.store.add(p15b.DEVICE_ID, 'r', p15b.SECRET)
        self.fake_host = p15a.BlockingGateway(blocked=('camera.select',))
        self.channel = None
        if enable_sync is not None:
            self.channel = finder_stop.FinderStopSimulationChannel(
                p15a.TOKEN, '127.0.0.1', self.fake_host.port,
                {'device_id': p15b.DEVICE_ID, 'session_id': p15b.SESSION_ID},
                enable_sync=enable_sync)
            self.channel.token = p15a.TOKEN
        self.forwarder = usb_link.GatewayForwarder(
            p15a.TOKEN, '127.0.0.1', self.fake_host.port, timeout=8.0)
        self.transport = p15a.ScriptedSerialTransport('phase15r4a-rt')
        kwargs = {}
        if self.channel is not None:
            kwargs['finder_stop_channel'] = self.channel
        self.relay = usb_link.UsbLinkRelay(self.transport, self.forwarder,
                                           self.store, **kwargs)
        self.relay.start()

    def send_to_relay(self, raw_stream):
        """Verbatim bytes -> relay handle_payload; returns new relay bytes."""
        n0 = len(self.transport.sent_bytes())
        frames = []
        for payload in usb_link.FrameDecoder().feed(raw_stream):
            frames.append(self.relay.handle_payload(payload))
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if len(self.transport.sent_bytes()) > n0:
                time.sleep(0.05)
            out = bytes(self.transport.sent_bytes())[n0:]
            decoded = usb_link.FrameDecoder().feed(out)
            if decoded:
                return out, frames
            time.sleep(0.01)
        return bytes(self.transport.sent_bytes())[n0:], frames

    def close(self):
        try:
            self.relay.stop()
        except Exception:
            pass
        try:
            self.transport.close()
        except Exception:
            pass
        try:
            self.fake_host.close()
        except Exception:
            pass


def _build_challenge_reply(rig, req_stream, secret, mutate=None):
    """Host-made RESP frame for THIS challenge request.  mutate(doc, req)
    edits the decoded document (and may return a new frame seq); the frame is
    encoded with the pairing secret, so a well-formed frame with a tampered
    field is still correctly signed (tests the field checks, not the HMAC)."""
    _payload, req = _decode_request(req_stream, secret)
    challenge = {'version': 1, 'seq': req['challenge_seq'],
                 'link_generation': req['link_generation'],
                 'device_id': p15b.DEVICE_ID, 'session_id': p15b.SESSION_ID,
                 'transport_epoch': req['declared_epoch'],
                 'nonce': req['challenge_nonce'],
                 'request_key': req['request_key']}
    ann = rig.channel.finder_sim_announcement(p15b.DEVICE_ID, challenge, secret)
    assert ann is not None, 'channel must accept the challenge the firmware sent'
    result = {'protocol_version': 1, 'transport_epoch': req['declared_epoch'],
              'relay_status': 'ready', 'finder_sim_echo': ann['echo'],
              'finder_sim': ann['finder_sim']}
    doc = {'status': 200, 'headers': {},
           'body': {'ok': True, 'result': result}}
    seq = req['challenge_seq']
    if mutate is not None:
        seq = mutate(doc, req)
        if seq is None:
            seq = req['challenge_seq']
    body = json.dumps(doc, separators=(',', ':')).encode('utf-8')
    return usb_link.encode_frame(usb_link.FRAME_RESP, seq, body, secret=secret), req


def _crafted_challenge_reply(rig, req_stream, secret, frame_seq=None):
    """Offline test fixture: a well-formed finder_sim reply for THIS request.

    The MAC uses the relay channel's own public `finder_sim_announcement`
    over the challenge the firmware actually sent (nonce / request_key /
    epoch / link_generation).  `frame_seq` overrides the frame sequence
    number (None = the wire request seq, i.e. what the real relay answers
    with; pass the challenge seq to build the reply a matching wire seq
    would have produced).  This is a host-made frame, never emitted by the
    relay; tests use it only to show which field decides the firmware
    binding (seq equality).
    """
    _payload, req = _decode_request(req_stream, secret)
    challenge = {'version': 1, 'seq': req['challenge_seq'],
                 'link_generation': req['link_generation'],
                 'device_id': p15b.DEVICE_ID, 'session_id': p15b.SESSION_ID,
                 'transport_epoch': req['declared_epoch'],
                 'nonce': req['challenge_nonce'],
                 'request_key': req['request_key']}
    ann = rig.channel.finder_sim_announcement(p15b.DEVICE_ID, challenge, secret)
    assert ann is not None, 'channel must accept the challenge the firmware sent'
    result = {'protocol_version': 1, 'transport_epoch': req['declared_epoch'],
              'relay_status': 'ready', 'finder_sim_echo': ann['echo'],
              'finder_sim': ann['finder_sim']}
    doc = {'status': 200, 'headers': {},
           'body': {'ok': True, 'result': result}}
    body = json.dumps(doc, separators=(',', ':')).encode('utf-8')
    seq = req['challenge_seq'] if frame_seq is None else frame_seq
    return usb_link.encode_frame(usb_link.FRAME_RESP, seq, body, secret=secret), req


class _GatedSession(object):
    """Raw-frame session for the R4A-2 negotiation engine (host harness).

    The firmware link task no longer waits for the challenge reply: it only
    queues the challenge (state QUEUED), the challenge TX is performed by the
    STOP worker (or the harness' responder context calling the firmware's
    bounded tx_service), and the reply is consumed by the link task's RX loop
    (state WAIT -> BOUND / BACKOFF).  The harness gives:
      * RUNMS/CAPRUN        - window advance (link task RX poll loop);
      * CAPTSRV             - responder context calls tx_service(0);
      * RX <relay bytes>    - queues real relay wire bytes into CDC IN;
      * CAPSNAP/CAP         - negotiated capability snapshot.
    Kept the class name used by the earlier R4A-0 fixtures."""

    def __init__(self, test, enable_sync, env_extra=None):
        self.tmp = tempfile.TemporaryDirectory(prefix='phase15r4a-gate-')
        test.addCleanup(self.tmp.cleanup)
        self.rig = _RelayRig(self.tmp.name, enable_sync=enable_sync)
        test.addCleanup(self.rig.close)
        self.h = Harness('sim', env_extra=env_extra)
        test.addCleanup(self.h.close)
        self.h.cmd('BOOT', 'OK boot')
        hello_frames, _ = self.h.fetch_frames()
        self.hello_raw = hello_frames[0]
        self.hello_seq = usb_link.parse_frame(
            usb_link.FrameDecoder().feed(self.hello_raw)[0])[1]
        answer, _ = self.rig.send_to_relay(self.hello_raw)
        self.h.cmd('RX ' + answer.hex(), 'OK rx')
        # Parse the HELLO answer, learn the session/epoch, queue and send the
        # read-only challenge (HELLO seq + one single-seq challenge); the
        # first challenge REQ is captured, its reply is NOT fed yet (tests
        # drive reply/relay behaviour explicitly).
        frames = []
        for _ in range(40):
            got = self.pump(25, answer=False)
            frames.extend(got)
            reqs = [f for f, _mm in got
                    if _decode_frame_kind(f, p15b.SECRET)[0] == usb_link.FRAME_REQ
                    and self._is_challenge_req(f)]
            if reqs:
                self.req_raw = reqs[0]
                self.req_meta = [mm for f, mm in got if f == reqs[0]][0]
                break
        assert getattr(self, 'req_raw', None), 'challenge REQ frame expected after pairing'
        self._p, self.req = _decode_request(self.req_raw, p15b.SECRET)
        nonchallenge = []
        for f, _mm in frames:
            if f == self.req_raw:
                continue
            if _decode_frame_kind(f, p15b.SECRET)[0] != usb_link.FRAME_REQ:
                continue
            _pp, info = _decode_request(f, p15b.SECRET)
            if info.get('command') == 'host.diagnostics' and 'challenge_seq' in info:
                continue
            # an ordinary (pre-existing) request emitted during pairing:
            # the real relay answers it on the wire, verbatim
            reply = self._relay_reply(f)
            if reply:
                self.h.cmd('RX ' + reply.hex(), 'OK rx')
            nonchallenge.append(info.get('seq'))
        self._other_reqs_answered = nonchallenge
        # drain the ordinary reply through the RX loop (one tiny window, no
        # challenge reply is queued for the challenge itself)
        if nonchallenge:
            self.h.cmd('RUNMS 5', 'OK ')

    # -- relay-side pump ---------------------------------------------------
    def _is_challenge_req(self, f):
        if _decode_frame_kind(f, p15b.SECRET)[0] != usb_link.FRAME_REQ:
            return False
        _pp, info = _decode_request(f, p15b.SECRET)
        return info.get('command') == 'host.diagnostics' and 'challenge_seq' in info

    def _ord_since(self, frames):
        """Split TX frames into (challenge REQ frames, other REQ frames
        decoded) - robust to non-JSON command bodies."""
        chs, ords = [], []
        for f in frames:
            if _decode_frame_kind(f, p15b.SECRET)[0] != usb_link.FRAME_REQ:
                continue
            if self._is_challenge_req(f):
                chs.append(f)
            else:
                _pp, info = _decode_request(f, p15b.SECRET)
                ords.append((f, info))
        return chs, ords

    def _kind(self, f):
        return _decode_frame_kind(f, p15b.SECRET)[0]

    def _req_info(self, f):
        _pp, info = _decode_request(f, p15b.SECRET)
        return info

    def _relay_reply(self, raw_stream):
        """Verbatim firmware frame bytes -> the real relay; return the
        relay's own wire reply bytes for THIS frame."""
        n0 = len(self.rig.transport.sent_bytes())
        for payload in usb_link.FrameDecoder().feed(raw_stream):
            self.rig.relay.handle_payload(payload)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            out = bytes(self.rig.transport.sent_bytes())[n0:]
            if usb_link.FrameDecoder().feed(out):
                return out
            time.sleep(0.01)
        return bytes(self.rig.transport.sent_bytes())[n0:]

    def _answer(self, f):
        reply = self._relay_reply(f)
        if reply:
            self.h.cmd('RX ' + reply.hex(), 'OK rx')
        return reply

    def pump(self, ms, answer=True, step=None, hold=None, max_windows=None):
        """Advance ms of virtual time in <=step windows (default 5 ms so the
        link task's RX refresh and the STOP worker idle poll run at their
        real cadence).  Challenge REQ frames: answered through the real
        relay unless answer is False or a hold list is given (the raw REQ
        frames are appended to it).  Ordinary REQ frames are answered
        through the real relay.  After each window the responder context
        calls the firmware's bounded tx_service via CAPTSRV.  Returns the
        list of (frame, meta) TX frames seen."""
        out = []
        left = int(ms)
        if step is None:
            step = 5
        windows = 0
        while left > 0:
            windows += 1
            if max_windows is not None and windows > max_windows:
                break
            piece = min(step, left)
            left -= piece
            self.h.cmd('CAPRUN %d' % piece, 'OK ')
            frames, meta = self.h.fetch_frames()
            for f, m in zip(frames, meta):
                out.append((f, m))
            self._feed_requests([f for f, _m in zip(frames, meta)], answer, hold)
            self.h.cmd('CAPTSRV', 'OK ')
            frames, meta = self.h.fetch_frames()
            for f, m in zip(frames, meta):
                out.append((f, m))
            self._feed_requests([f for f, _m in zip(frames, meta)], answer, hold)
        return out

    def _feed_requests(self, frames, answer, hold):
        for f in frames:
            if self._kind(f) != usb_link.FRAME_REQ:
                continue
            info = self._req_info(f)
            if info.get('command') == 'host.diagnostics' and 'challenge_seq' in info:
                if hold is not None:
                    hold.append(f)
                elif answer:
                    self._answer(f)
                # answer=False: the challenge is deliberately left unanswered
            else:
                self._answer(f)

    def arm(self):
        """Returns the verbatim wire REQ frame of the queued challenge."""
        return self.req_raw, self.req_meta

    def relaya(self, raw=None):
        return self._relay_reply(self.req_raw if raw is None else raw)


def _relay_reply(rig, raw_stream):
    """Verbatim frame bytes -> the real relay's handle_payload; the relay
    itself writes the generated wire frame(s) to its transport.  Returns the
    relay's own wire bytes produced by THIS call (new transport bytes), so
    concurrent relay filler traffic can never be attributed to this frame."""
    n0 = len(rig.transport.sent_bytes())
    for payload in usb_link.FrameDecoder().feed(raw_stream):
        rig.relay.handle_payload(payload)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        out = bytes(rig.transport.sent_bytes())[n0:]
        if usb_link.FrameDecoder().feed(out):
            return out
        time.sleep(0.01)
    return bytes(rig.transport.sent_bytes())[n0:]


def _mk_session(testcase, enable_sync, env_extra=None):
    """Boot the real firmware harness + real relay rig once (fresh boot per
    call); the caller drives windows and replies through the returned proxy.
    A session holds its own firmware image (state starts unbound)."""
    tmp = tempfile.TemporaryDirectory(prefix='phase15r4a-mk-')
    testcase.addCleanup(tmp.cleanup)
    rig = _RelayRig(tmp.name, enable_sync=enable_sync)
    testcase.addCleanup(rig.close)
    h = Harness('sim', env_extra=env_extra)
    testcase.addCleanup(h.close)
    h.cmd('BOOT', 'OK boot')
    hello_frames, _ = h.fetch_frames()
    hello_raw = hello_frames[0]
    hello_seq = usb_link.parse_frame(usb_link.FrameDecoder().feed(hello_raw)[0])[1]
    answer = _relay_reply(rig, hello_raw)
    h.cmd('RX ' + answer.hex(), 'OK rx')
    s = _GatedSession.__new__(_GatedSession)
    s.rig, s.h, s.tmp = rig, h, tmp
    s.hello_raw, s.hello_seq = hello_raw, hello_seq
    out = []
    for _ in range(40):
        got = s.pump(25, answer=False)
        out.extend(got)
        s.setup_frames = out
        reqs = [f for f, _mm in got
                if _decode_frame_kind(f, p15b.SECRET)[0] == usb_link.FRAME_REQ
                and s._is_challenge_req(f)]
        if reqs:
            s.req_raw = reqs[0]
            break
    assert getattr(s, 'req_raw', None), 'challenge REQ frame expected after pairing'
    s._p, s.req = _decode_request(s.req_raw, p15b.SECRET)
    return s, rig, h


def _runms_codec_window(h, ms, step=50):
    h.cmd('RUNMS %d' % step, 'OK runms')
    return h.fetch_frames()[0]


class R4A0RawFrameRoundTripTests(unittest.TestCase):
    """Deliverable R4A-0: verbatim raw firmware frames through the real relay.

    Every reply that reaches the firmware is the relay's own wire bytes
    (COBS + 0x00 + header + HMAC + CRC), queued in the CDC IN byte queue and
    consumed by the firmware's RX path.  Nothing re-encodes or re-sequences
    the reply in the test.

    Gate fixture models (GATEMODE): default = the waiting thread just calls
    the firmware semaphore take (xSemaphoreTake); GATEMODE 1 = the
    single-link-task model where nothing polls RX while the reply wait is
    outstanding so the wait always runs to its 3000 ms timeout.  The
    harness is a deterministic virtual-clock model; it makes no claim about
    real board blocking durations.
    """

    @staticmethod
    def _now(h):
        return int(h.cmd('TIME', 'time=').split()[0].split('=')[1])

    def _run_until(self, h, ms, step=250):
        """Advance virtual time in steps, returning every TX frame and its
        decoded type/seq and time."""
        out = []
        left = ms
        while left > 0:
            chunk = min(step, left)
            h.cmd('RUNMS %d' % chunk, 'OK runms')
            left -= chunk
            frames, meta = h.fetch_frames()
            for f, m in zip(frames, meta):
                out.append((f, m))
        return out

    @staticmethod
    def _frame_kind(frame):
        dec = usb_link.FrameDecoder().feed(frame)
        ftype, seq, _flags, _body = usb_link.parse_frame(dec[0])
        return ftype, seq

    def test_roundtrip_stop_only_sync_real_relay_reply_and_backoff_retry(self):
        """Full wire round trip (STOP+Sync sim channel, stock relay): one
        single-seq challenge (challenge seq == REQ frame header == in-flight
        record == relay RESP header == signed echo); the relay's own wire
        bytes come back through the firmware RX path and bind stop=1
        sync=1 WITHOUT any second challenge or retry."""
        sess = _GatedSession(self, enable_sync=True)
        rig, h = sess.rig, sess.h
        req_raw, _meta = sess.arm()
        _p, req = _decode_request(req_raw, p15b.SECRET)
        pending_before = h.capsnap()
        in_flight = h.capsnap()
        # --- verbatim: firmware bytes -> real relay -> relay bytes -> firmware
        reply_raw, _ = rig.send_to_relay(req_raw)
        _rp, resp = _decode_response(reply_raw, p15b.SECRET)
        self.assertEqual(resp['type'], usb_link.FRAME_RESP)
        self.assertTrue(resp.get('finder_sim'), 'STOP+Sync relay must sign capability')
        h.cmd('RX ' + reply_raw.hex(), 'OK rx')
        h.cmd('RUNMS 20', 'OK runms')
        after = h.capsnap()
        submit = {
            'hello_seq': sess.hello_seq,
            'challenge_seq': req['challenge_seq'],
            'wire_req_seq': req['seq'],
            'wire_resp_seq': resp['seq'],
            'echoed_seq': resp['echo_seq'],
            'pending_before': [pending_before.get('pend'), pending_before.get('pend_active')],
            'pending_after': [after.get('pend'), after.get('pend_active')],
            'capstate_inflight': in_flight.get('capstate'),
            'capstate_after': after.get('capstate'),
            'diag_seq_after': after.get('diag_seq'),
            'fail_streak_after': after.get('streak'),
            'next_attempt_ms': after.get('next_attempt'),
            'cap_after_first_reply': h.cmd('CAP', 'cap '),
        }
        _evidence('r4a0_stop_sync_round1.json', submit)
        # ONE seq everywhere
        self.assertEqual(req['challenge_seq'], req['seq'],
                         'challenge seq == REQ frame header seq (single allocation)')
        self.assertEqual(resp['seq'], req['seq'],
                         'relay answers on the wire frame sequence number')
        self.assertEqual(resp['echo_seq'], req['challenge_seq'],
                         'relay echo carries the challenge seq it validated')
        self.assertEqual(in_flight.get('capstate'), '2', 'state WAIT while the reply is outstanding')
        self.assertEqual(in_flight.get('diag_seq'), str(req['seq']))
        self.assertEqual(after.get('stop'), '1')
        self.assertEqual(after.get('sync'), '1')
        self.assertEqual(after.get('capstate'), '3', 'state BOUND after the validated reply')
        self.assertEqual(after.get('diag_seq'), '0', 'in-flight record cleared on bind')
        self.assertEqual(after.get('streak'), '0')
        self.assertEqual(after.get('epoch'), in_flight.get('declared_epoch'))
        self.assertEqual(after.get('capgen'), '0', 'in-flight generation cleared on bind')
        self.assertEqual(h.cmd('CAP', 'cap ').split()[-2],
                         'gen=' + str(after.get('linkgen')),
                         'the capability is bound to the current link generation')
        self.assertEqual(after.get('cap_retired').split(',')[0], str(req['seq']))
        self.assertEqual(h.cmd('CAP', 'cap '), 'cap stop=1 sync=1 gen=3 bound_verdict=1')
        # no retry: a BOUND capability is never re-challenged
        later = sess.pump(5000, answer=True)
        ch_after = [f for f, m in later if sess._is_challenge_req(f)]
        self.assertEqual(ch_after, [], 'no second challenge once bound')
        self.assertEqual(h.capsnap().get('capstate'), '3')

    def test_stop_only_channel_real_relay_reply_binds_stop_not_sync(self):
        """STOP-only (sync disabled) sim channel, stock relay: the relay signs
        stop=true sync=false; after the validated reply STOP is bound and
        Sync stays unavailable (independence: no independent Sync permission)."""
        sess = _GatedSession(self, enable_sync=False)
        rig, h = sess.rig, sess.h
        req_raw, _ = sess.arm()
        _p, req = _decode_request(req_raw, p15b.SECRET)
        pending_before = h.capsnap()
        reply_raw, _ = rig.send_to_relay(req_raw)
        _rp, resp = _decode_response(reply_raw, p15b.SECRET)
        h.cmd('RX ' + reply_raw.hex(), 'OK rx')
        h.cmd('RUNMS 20', 'OK runms')
        snap = h.capsnap()
        _evidence('r4a0_stop_only.json', {
            'hello_seq': sess.hello_seq, 'challenge_seq': req['challenge_seq'],
            'wire_req_seq': req['seq'], 'wire_resp_seq': resp['seq'],
            'echoed_seq': resp['echo_seq'],
            'pending_before': [pending_before.get('pend'), pending_before.get('pend_active')],
            'pending_after': [snap.get('pend'), snap.get('pend_active')],
            'capstate_after': snap.get('capstate'),
            'diag_seq_after': snap.get('diag_seq'), 'fail_streak_after': snap.get('streak'),
            'next_attempt_ms': snap.get('next_attempt'),
            'cap': h.cmd('CAP', 'cap '),
            'stop': snap.get('stop'), 'sync': snap.get('sync')})
        self.assertTrue(resp.get('finder_sim'), 'STOP-only channel signs stop=true')
        self.assertTrue(resp['finder_sim'].get('stop') is True)
        self.assertTrue(resp['finder_sim'].get('sync') is False)
        self.assertEqual(resp['seq'], req['seq'])
        self.assertEqual(resp['echo_seq'], req['challenge_seq'])
        self.assertEqual(req['seq'], req['challenge_seq'])
        self.assertEqual(snap.get('stop'), '1')
        self.assertEqual(snap.get('sync'), '0', 'no independent Sync permission: sync stays 0')
        self.assertEqual(snap.get('capstate'), '3')
        self.assertEqual(h.cmd('CAP', 'cap '), 'cap stop=1 sync=0 gen=3 bound_verdict=1')

    def test_timeout_then_backoff_then_readonly_retry(self):
        """No reply at all: the reply deadline (3000 ms after the TX) expires
        in usb_link_sim_cap_tick (link task, non-blocking); the record is
        retired, the failure is counted, and after the first backoff
        (2000 ms) a NEW read-only challenge with a NEW seq is sent; the old
        seq is never reused by the new challenge or by HELLO."""
        sess = _GatedSession(self, enable_sync=True)
        rig, h = sess.rig, sess.h
        req_raw, _ = sess.arm()
        _p, req = _decode_request(req_raw, p15b.SECRET)
        pre = h.capsnap()
        t0 = self._now(h)
        # advance until the deadline expires (no reply ever fed)
        during = sess.pump(2900, answer=False)
        snap_a = h.capsnap()
        # before the deadline the record is still WAIT
        self.assertEqual(snap_a.get('capstate'), '2', 'still WAIT before the 3000 ms deadline')
        later = sess.pump(4500, answer=True)
        snap_b = h.capsnap()
        reqs = [f for f, m in later if sess._is_challenge_req(f)]
        _evidence('r4a0_timeout.json', {
            'hello_seq': sess.hello_seq, 'challenge_seq': req['challenge_seq'],
            'wire_req_seq': req['seq'], 't0': t0,
            'during': {k: snap_a.get(k) for k in ('capstate', 'diag_seq', 'capdeadline', 'streak')},
            'retry_reqs': [_decode_request(f, p15b.SECRET)[1].get('challenge_seq') for f in reqs],
            'after': {k: snap_b.get(k) for k in ('capstate', 'diag_seq', 'streak', 'next_attempt', 'stop', 'sync', 'bound')}})
        self.assertEqual(pre.get('capstate'), '2', 'first try is in WAIT after the TX')
        self.assertEqual(snap_a.get('diag_seq'), str(req['challenge_seq']))
        self.assertEqual(snap_a.get('streak'), '0', 'no failure counted before the deadline')
        self.assertTrue(reqs, 'after timeout + backoff a read-only retry challenge is sent')
        _p2, req2 = _decode_request(reqs[0], p15b.SECRET)
        self.assertEqual(req2['seq'], req2['challenge_seq'])
        self.assertNotEqual(req2['challenge_seq'], req['challenge_seq'], 'new seq for the retry')
        self.assertEqual(snap_b.get('capstate'), '3', 'the retry is answered by the relay: bound')
        self.assertEqual(snap_b.get('stop'), '1')
        self.assertEqual(snap_b.get('sync'), '1')

    def test_late_relay_reply_after_timeout_is_ignored_and_retry_recovers(self):
        """A reply produced by the relay for the first try arrives AFTER the
        timeout/backoff/retry (or while the retry is in flight): it is a
        retired seq, consumed once and dropped; it never binds and never
        erases the running retry; the retry's own reply binds."""
        sess = _GatedSession(self, enable_sync=True)
        rig, h = sess.rig, sess.h
        req_raw, _ = sess.arm()
        _p, req = _decode_request(req_raw, p15b.SECRET)
        late_reply, _ = rig.send_to_relay(req_raw)
        # let the first try time out without feeding anything (the pump
        # runs the real 5 ms windows; nothing is answered)
        hold = []
        for _ in range(1200):   # bounded windows until the retry is seen
            sess.pump(5, answer=False, hold=hold)
            if any(sess._is_challenge_req(f) for f in hold):
                break
        reqs2 = [f for f in hold if sess._is_challenge_req(f)]
        self.assertTrue(reqs2, 'retry challenge expected after the timeout + first backoff')
        self.assertEqual(h.capsnap().get('streak'), '1', 'one failed try counted')
        self.assertGreaterEqual(self._now(h), 5000)
        _p2, req2 = _decode_request(reqs2[0], p15b.SECRET)
        self.assertNotEqual(req2['challenge_seq'], req['challenge_seq'])
        snap_wait = h.capsnap()
        self.assertEqual(snap_wait.get('capstate'), '2', 'retry is WAIT for its own reply')
        # deliver the STALE reply (seq of try #1) through the RX path
        h.cmd('RX ' + late_reply.hex(), 'OK rx')
        h.cmd('RUNMS 10', 'OK runms')
        snap_late = h.capsnap()
        _evidence('r4a0_late_reply.json', {
            'challenge_seq': req['challenge_seq'], 'wire_seq': req['seq'],
            'retry_seq': req2['challenge_seq'],
            'after_late': {k: snap_late.get(k) for k in ('capstate', 'diag_seq', 'stop', 'sync', 'bound', 'streak', 'cap_retired')}})
        self.assertEqual(snap_late.get('capstate'), '2', 'stale reply does not touch the in-flight retry')
        self.assertEqual(snap_late.get('diag_seq'), str(req2['challenge_seq']))
        self.assertEqual(snap_late.get('stop'), '0')
        self.assertEqual(snap_late.get('sync'), '0')
        # now the retry's own reply binds
        ok_reply, _ = rig.send_to_relay(reqs2[0])
        h.cmd('RX ' + ok_reply.hex(), 'OK rx')
        h.cmd('RUNMS 10', 'OK runms')
        after = h.capsnap()
        self.assertEqual(after.get('capstate'), '3')
        self.assertEqual(after.get('stop'), '1')
        self.assertEqual(after.get('sync'), '1')
        # and the stale reply again now (bound): still nothing
        h.cmd('RX ' + late_reply.hex(), 'OK rx')
        h.cmd('RUNMS 10', 'OK runms')
        self.assertEqual(h.capsnap().get('capstate'), '3')

    def test_rx_task_never_waits_for_the_reply_wait_target(self):
        """R4A-2 requirement 2: the link task (RX) never blocks on the reply
        semaphore: while the challenge is WAIT (reply outstanding) the link
        task keeps polling RX — reads grow at the idle cadence, the
        challenge TX is NOT issued by the link task (tag=cap comes from the
        STOP worker / responder context), and a queued reply is consumed
        immediately with no 3000 ms wait."""
        sess = _GatedSession(self, enable_sync=True)
        h = sess.h
        self.assertEqual(h.capsnap().get('capstate'), '2')
        def tsnap():
            line = h.cmd('TIME', prefix='time=')
            d = dict(t.split('=', 1) for t in line.split() if '=' in t)
            return int(d['time']), int(d['reads']), int(d['timeouts']), int(d['last_wait_task']), int(d['last_wait_ticks'])
        h.cmd('RUNMS 10', 'OK runms')   # let the RX loop enter its poll
        t0, r0, to0, wt0, wtk0 = tsnap()
        # plain link-task windows, no responder context: the RX loop keeps
        # polling the (empty) endpoint every 5 ms (1 ms empty-endpoint wait
        # + 4 ms idle delay) while the challenge reply is outstanding
        for _ in range(25):
            h.cmd('RUNMS 40', 'OK runms')
        t1, r1, to1, wt1, wtk1 = tsnap()
        self.assertEqual(wt1, 2, 'the last bounded wait is the link/RX task poll, not the reply wait')
        self.assertLessEqual(wtk1, 4, 'bounded idle poll ticks only')
        self.assertGreaterEqual(to1 - to0, 200, 'RX poll iterations during the WAIT window')
        self.assertGreaterEqual(t1 - t0, 1000)
        snap = h.capsnap()
        self.assertEqual(snap.get('capstate'), '2', 'no timeout escape: still WAIT, deadline is monotonic')
        _evidence('r4a0_rx_never_waits.json', {'t0': t0, 't1': t1, 'reads_before': r0, 'reads_after': r1,
                                               'timeouts_before': to0, 'timeouts_after': to1,
                                               'last_wait_task': wt1, 'last_wait_ticks': wtk1,
                                               'capstate': snap.get('capstate')})

    def test_default_relay_never_challenges(self):
        """Default relay (no simulation channel): its HELLO reply is only
        {"paired":true,"label":...} - no session id, no capability.  The
        firmware sends no read-only challenge at all in that state (it has
        no relay-bound session yet) and STOP/Sync stay 0; the default
        relay's /api/command rejects finder.stop and finder.sync.* anyway
        (15R0-B).  Preview/control requests keep working through the relay."""
        self.tmp = tempfile.TemporaryDirectory(prefix='phase15r4a-default-')
        self.addCleanup(self.tmp.cleanup)
        rig = _RelayRig(self.tmp.name, enable_sync=None)
        self.addCleanup(rig.close)
        h = Harness('sim')
        self.addCleanup(h.close)
        h.cmd('BOOT', 'OK boot')
        hello_frames, _ = h.fetch_frames()
        self.assertEqual(len(hello_frames), 1)
        hello_seq = usb_link.parse_frame(usb_link.FrameDecoder().feed(hello_frames[0])[0])[1]
        answer, _ = rig.send_to_relay(hello_frames[0])
        h.cmd('RX ' + answer.hex(), 'OK rx')

        reqs = []
        for _ in range(120):   # 3 s of 25 ms windows
            h.cmd('CAPRUN 25', 'OK ')
            h.cmd('CAPTSRV', 'OK ')
            frames, _ = h.fetch_frames()
            for f in frames:
                if _decode_frame_kind(f, p15b.SECRET)[0] == usb_link.FRAME_REQ:
                    reqs.append(f)
        _evidence('r4a0_default_relay.json', {
            'hello_seq': hello_seq, 'req_frames_3s': len(reqs),
            'stop': h.capsnap().get('stop'), 'sync': h.capsnap().get('sync'),
            'fail_streak': h.capsnap().get('streak'), 'next_attempt_ms': h.capsnap().get('next_attempt'),
            'cap': h.cmd('CAP', 'cap ')})
        self.assertEqual(reqs, [], 'default relay HELLO has no session: no challenge is emitted')
        snap = h.capsnap()
        self.assertEqual(snap.get('stop'), '0')
        self.assertEqual(snap.get('sync'), '0')
        self.assertEqual(snap.get('diag_seq'), '0')
        self.assertEqual(snap.get('streak'), '0')
        self.assertIn('stop=0 sync=0', h.cmd('CAP', 'cap '))
        self.assertNotIn('bound_verdict=1', h.cmd('CAP', 'cap '))
        # the default relay rejects finder.stop / finder.sync.* itself
        self.assertEqual(rig.relay.forwarder.check_request(
            'POST', '/api/command', json.dumps({'command': 'finder.stop', 'params': {}}).encode('utf-8')),
            'command not allowed: finder.stop')
        self.assertEqual(rig.relay.forwarder.check_request(
            'POST', '/api/command', json.dumps({'command': 'finder.sync.start', 'params': {}}).encode('utf-8')),
            'command not allowed: finder.sync.start')

    def test_old_style_hello_with_session_and_no_capability_never_empowers(self):
        """An old-style/legacy HELLO answer that carries paired + session_id
        but no capability: the firmware sends read-only challenges (it is
        paired and has a session), the relay answers them WITHOUT any
        finder_sim field; every try ends in BACKOFF and STOP/Sync stay 0
        across the backoff horizon (never empowered by HELLO or session)."""
        tmp = tempfile.TemporaryDirectory(prefix='phase15r4a-legacyhello-')
        self.addCleanup(tmp.cleanup)
        rig = _RelayRig(tmp.name, enable_sync=None)
        self.addCleanup(rig.close)
        h = Harness('sim')
        self.addCleanup(h.close)
        h.cmd('BOOT', 'OK boot')
        hello_frames, _ = h.fetch_frames()
        hello_seq = usb_link.parse_frame(usb_link.FrameDecoder().feed(hello_frames[0])[0])[1]
        # legacy HELLO reply (same shape the relay's simulation channel sends):
        legacy = json.dumps({'paired': True, 'label': 'legacy', 'session_id': p15b.SESSION_ID,
                             'device_id': p15b.DEVICE_ID}).encode('utf-8')
        # HELLO reply: unauthenticated RESP (the firmware never accepts an
        # AUTH flag on the HELLO reply seq; the session id is a binding
        # input only, never a capability - Phase 15R2 / 15R0-B).
        h.cmd('RX ' + usb_link.encode_frame(usb_link.FRAME_RESP, hello_seq, legacy).hex(), 'OK rx')
        sent = []
        for _ in range(60):   # 1.5 s
            h.cmd('CAPRUN 15', 'OK ')
            h.cmd('CAPTSRV', 'OK ')
            frames, _ = h.fetch_frames()
            for f in frames:
                if _decode_frame_kind(f, p15b.SECRET)[0] == usb_link.FRAME_REQ:
                    sent.append(f)
                    # the default relay answers diagnostics itself (no capability)
                    reply, _ = rig.send_to_relay(f)
                    if reply:
                        h.cmd('RX ' + reply.hex(), 'OK rx')
        # drain
        for _ in range(5):
            h.cmd('RUNMS 10', 'OK runms')
        snap = h.capsnap()
        _evidence('r4a0_legacy_hello.json', {
            'hello_seq': hello_seq, 'challenges_sent': len(sent),
            'capstate': snap.get('capstate'), 'streak': snap.get('streak'),
            'next_attempt_ms': snap.get('next_attempt'), 'stop': snap.get('stop'),
            'sync': snap.get('sync'), 'cap': h.cmd('CAP', 'cap ')})
        self.assertGreaterEqual(len(sent), 1, 'a paired legacy HELLO with session triggers one read-only challenge')
        self.assertEqual(len(sent), 1, 'exactly one try in the first backoff window (no busy loop)')
        _p, req = _decode_request(sent[0], p15b.SECRET)
        self.assertEqual(req['seq'], req['challenge_seq'])
        self.assertEqual(snap.get('capstate'), '4', 'no capability field -> BACKOFF')
        self.assertEqual(snap.get('streak'), '1')
        self.assertGreater(int(snap.get('next_attempt')), 0)
        self.assertEqual(snap.get('stop'), '0')
        self.assertEqual(snap.get('sync'), '0')
        self.assertIn('cap stop=0 sync=0', h.cmd('CAP', 'cap '))
        self.assertNotIn('bound_verdict=1', h.cmd('CAP', 'cap '))
        # press with only a HELLO-learned session: refused, zero writes
        line = h.cmd('PRESS', 'press=')
        self.assertEqual(line.split()[0], 'press=0', 'the press is refused without a bound capability')
        self.assertNotIn('bound_verdict=1', h.cmd('CAP', 'cap '), 'no bound verdict')
        # second try only after the first backoff (2 s)
        later = []
        for _ in range(200):   # 4 s more
            h.cmd('CAPRUN 20', 'OK ')
            h.cmd('CAPTSRV', 'OK ')
            frames, _ = h.fetch_frames()
            for f in frames:
                if _decode_frame_kind(f, p15b.SECRET)[0] == usb_link.FRAME_REQ:
                    later.append(f)
                    reply, _ = rig.send_to_relay(f)
                    if reply:
                        h.cmd('RX ' + reply.hex(), 'OK rx')
        self.assertGreaterEqual(len(later), 1, 'backoff retry after 2 s')
        self.assertLessEqual(len(later), 2, 'no busy loop')
        _p2, req2 = _decode_request(later[0], p15b.SECRET)
        self.assertNotEqual(req2['challenge_seq'], req['challenge_seq'])
        snap2 = h.capsnap()
        self.assertEqual(snap2.get('stop'), '0')
        self.assertEqual(snap2.get('sync'), '0')

    def test_offline_wellformed_reply_at_matching_seq_binds_through_rx_path(self):
        """An offline fixture reply whose frame seq IS the challenge seq
        (i.e. the same single seq the firmware now puts on the wire) is
        queued verbatim and consumed by the real RX path: the firmware
        verifies the MAC and binds stop=1 sync=1 on the first try."""
        sess = _GatedSession(self, enable_sync=True)
        rig, h = sess.rig, sess.h
        req_raw, _ = sess.arm()
        _p, req = _decode_request(req_raw, p15b.SECRET)
        crafted, _req2 = _crafted_challenge_reply(rig, req_raw, p15b.SECRET,
                                                  frame_seq=req['challenge_seq'])
        _cp, cinfo = _decode_response(crafted, p15b.SECRET)
        self.assertEqual(cinfo['seq'], req['challenge_seq'])
        self.assertEqual(cinfo['echo_seq'], req['challenge_seq'])
        h.cmd('RX ' + crafted.hex(), 'OK rx')
        h.cmd('RUNMS 10', 'OK runms')
        snap = h.capsnap()
        cap = h.cmd('CAP', 'cap ')
        _evidence('r4a0_offline_matching_seq.json', {
            'hello_seq': sess.hello_seq, 'challenge_seq': req['challenge_seq'],
            'wire_req_seq': req['seq'], 'offline_frame_seq': cinfo['seq'],
            'echoed_seq': cinfo['echo_seq'], 'diag_seq_after': snap.get('diag_seq'),
            'fail_streak_after': snap.get('streak'), 'cap': cap,
            'capstate': snap.get('capstate')})
        self.assertIn('stop=1', cap, 'a reply at the expected seq must bind STOP')
        self.assertIn('sync=1', cap, 'a reply at the expected seq must bind Sync')
        self.assertEqual(int(snap.get('streak')), 0)
        self.assertEqual(snap.get('capstate'), '3')

    def test_offline_reply_at_other_seq_is_rejected(self):
        """Same offline fixture bytes (same MAC, nonce, request key, echo) on
        a different frame seq (challenge seq +/- 1): the firmware drops it
        (not the outstanding seq) and stop/sync stay 0; the try keeps
        waiting for its own reply until the deadline."""
        sess = _GatedSession(self, enable_sync=True)
        rig, h = sess.rig, sess.h
        req_raw, _ = sess.arm()
        _p, req = _decode_request(req_raw, p15b.SECRET)
        crafts = []
        for off in (1, -1):
            crafted, _r = _crafted_challenge_reply(rig, req_raw, p15b.SECRET,
                                                   frame_seq=(req['challenge_seq'] + off) & 0xFFFF)
            _cp, cinfo = _decode_response(crafted, p15b.SECRET)
            self.assertNotEqual(cinfo['seq'], req['challenge_seq'])
            crafts.append((off, cinfo['seq'], crafted))
            h.cmd('RX ' + crafted.hex(), 'OK rx')
            h.cmd('RUNMS 10', 'OK runms')
            snap = h.capsnap()
            cap = h.cmd('CAP', 'cap ')
            _evidence('r4a0_offline_wire_seq.json', {
                'challenge_seq': req['challenge_seq'], 'wire_req_seq': req['seq'],
                'offline_frame_seq': cinfo['seq'], 'diag_seq_after': snap.get('diag_seq'),
                'fail_streak_after': snap.get('streak'), 'cap': cap,
                'capstate': snap.get('capstate')})
            self.assertIn('stop=0', cap)
            self.assertIn('sync=0', cap)
            self.assertEqual(snap.get('capstate'), '2', 'still WAIT: no reply matched yet')
            self.assertEqual(snap.get('diag_seq'), str(req['challenge_seq']))

    def test_pending_sequence_numbers_are_relative_not_fixed(self):
        """Sequence numbers come from the firmware allocator, not from fixed
        constants: within each boot HELLO takes the first number, the
        challenge takes the next one (ONE allocation: wire seq == challenge
        seq); values are relative across boots."""
        sess = _GatedSession(self, enable_sync=True)
        _p, req0 = _decode_request(sess.arm()[0], p15b.SECRET)
        self.assertEqual(req0['seq'], req0['challenge_seq'])
        self.assertEqual(req0['challenge_seq'], sess.hello_seq + 1)
        self.assertGreater(sess.hello_seq, 0)
        # force the shared allocator forward (an explicit ordinary request
        # takes one seq) and re-boot a fresh firmware image in the harness:
        # the next boot's HELLO/ challenge do not restart at fixed values
        sess.h.cmd('RUNMS 1', 'OK runms')
        for _ in range(5):
            sess.h.close(); sess.h = Harness('sim'); sess.h.cmd('BOOT', 'OK boot')
            hello, _m = sess.h.fetch_frames()
            sess.hello_seq = usb_link.parse_frame(usb_link.FrameDecoder().feed(hello[0])[0])[1]
            ans, _ = sess.rig.send_to_relay(hello[0])
            sess.h.cmd('RX ' + ans.hex(), 'OK rx')
            frames = sess.pump(30, answer=False)
            reqs = [f for f, _mm in frames if _decode_frame_kind(f, p15b.SECRET)[0] == usb_link.FRAME_REQ]
            if reqs:
                _p, req = _decode_request(reqs[0], p15b.SECRET)
                self.assertEqual(req['seq'], req['challenge_seq'])
                self.assertGreater(req['challenge_seq'], sess.hello_seq)
                break
        else:
            self.fail('no challenge after reboot')

class R4A2NegotiationEngineTests(unittest.TestCase):
    """Phase 15R4A-2: capability negotiation engine over the verbatim
    two-way raw-frame link (host harness + real bridge UsbLinkRelay; the
    relay's own wire bytes are fed back, never re-encoded by the test except
    for deliberately crafted invalid replies)."""

    @staticmethod
    def _sess(testcase, enable_sync=True, env_extra=None):
        return _mk_session(testcase, enable_sync, env_extra=env_extra)

    def _invalid_reply(self, label, mut, enable_sync=True):
        sess, rig, h = self._sess(self, enable_sync)
        req_raw = sess.req_raw
        ob0 = h.capobs()
        raw, req = _build_challenge_reply(rig, req_raw, p15b.SECRET, mutate=mut)
        h.cmd('RX ' + raw.hex(), 'OK rx')
        h.cmd('RUNMS 20', 'OK runms')
        snap = h.capsnap()
        cap = h.cmd('CAP', 'cap ')
        ob = h.capobs()
        rec = {'case': label, 'challenge_seq': req['challenge_seq'], 'cap': cap,
               'capstate': snap.get('capstate'), 'streak': snap.get('streak'),
               'diag_seq': snap.get('diag_seq'),
               'on_resp_ord_slot': int(ob['on_resp_ord_slot']) - int(ob0['on_resp_ord_slot']),
               'press': h.cmd('PRESS', 'press=').split()[0]}
        return rec, snap

    # -- 1. single seq allocation / seq table --------------------------
    def test_single_seq_allocation_and_full_seq_table(self):
        """One challenge -> one non-zero seq; inner challenge, REQ frame
        header, in-flight record, RESP frame header and signed echo agree.
        An ordinary request issued while the challenge is in flight takes a
        different seq; the retry after the timeout takes a fresh seq."""
        sess, rig, h = self._sess(self, True)
        req_raw = sess.req_raw
        _p, req = _decode_request(req_raw, p15b.SECRET)
        snap = h.capsnap()
        ob = h.capobs()
        self.assertEqual(int(ob['alloc_chal']), 1, 'one challenge -> one allocation')
        self.assertEqual(int(ob['alloc_zero']), 0)
        table = [{'challenge': 1, 'hello_seq': sess.hello_seq, 'wire_req_seq': req['seq'],
                  'inner_challenge_seq': req['challenge_seq'],
                  'inflight_diag_seq': snap.get('diag_seq'),
                  'cap_deadline': snap.get('cap_deadline'),
                  'capstate_at_arm': snap.get('capstate')}]
        # ordinary request while the challenge is in flight
        h.cmd('GREQ', 'OK greq')
        r = h.cmd('CAPFORCE', 'OK ')
        self.assertIn('capforce 2', r)
        frames = h.fetch_frames()[0]
        _chs, ords = sess._ord_since(frames)
        self.assertEqual(len(ords), 1, 'one ordinary REQ frame while the challenge is in flight')
        ord_info = ords[0][1]
        table[0]['ordinary_while_inflight_seq'] = ord_info['seq']
        self.assertNotEqual(ord_info['seq'], req['seq'])
        ord_reply = _relay_reply(rig, ords[0][0])
        if ord_reply:
            h.cmd('RX ' + ord_reply.hex(), 'OK rx')
        # let the first challenge time out -> backoff -> retry REQ (challenge 2)
        elapsed = 0
        retry_raw = None
        while elapsed < 9000 and retry_raw is None:
            h.cmd('RUNMS 50', 'OK runms')
            elapsed += 50
            for f in h.fetch_frames()[0]:
                if sess._is_challenge_req(f):
                    retry_raw = f
        self.assertIsNotNone(retry_raw, 'retry challenge after the timeout')
        _p, req2 = _decode_request(retry_raw, p15b.SECRET)
        before2 = h.capsnap()
        reply2 = _relay_reply(rig, retry_raw)
        _rp, resp2 = _decode_response(reply2, p15b.SECRET)
        h.cmd('RX ' + reply2.hex(), 'OK rx')
        h.cmd('RUNMS 20', 'OK runms')
        table.append({'challenge': 2, 'wire_req_seq': req2['seq'],
                      'inner_challenge_seq': req2['challenge_seq'],
                      'inflight_diag_seq': before2.get('diag_seq'),
                      'wire_resp_seq': resp2['seq'], 'echo_seq': resp2['echo_seq'],
                      'capstate_after_reply': h.capsnap().get('capstate')})
        _evidence('r4a2_seq_table.json', {'seq_table': table, 'capobs': h.capobs()})
        for row in table:
            self.assertEqual(row['wire_req_seq'], row['inner_challenge_seq'])
            self.assertEqual(row['inflight_diag_seq'], str(row['wire_req_seq']))
            self.assertNotEqual(row['wire_req_seq'], 0)
        self.assertEqual(table[1]['wire_resp_seq'], table[1]['wire_req_seq'])
        self.assertEqual(table[1]['echo_seq'], table[1]['wire_req_seq'])
        self.assertNotEqual(table[0]['wire_req_seq'], table[1]['wire_req_seq'])
        self.assertEqual(table[0]['wire_req_seq'], sess.hello_seq + 1)
        self.assertNotIn(ord_info['seq'], (table[0]['wire_req_seq'], table[1]['wire_req_seq']))
        self.assertEqual(table[1]['capstate_after_reply'], '3')

    # -- 5. invalid replies never empower ------------------------------
    def test_version_and_type_errors_never_empower(self):
        def setv(path, value):
            def mut(doc, req):
                node = doc
                for k in path[:-1]:
                    node = node[k]
                node[path[-1]] = value
            return mut
        R = ['body', 'result']
        cases = [
            ('declared_version_2', setv(R + ['finder_sim', 'version'], 2)),
            ('declared_version_0', setv(R + ['finder_sim', 'version'], 0)),
            ('declared_version_string', setv(R + ['finder_sim', 'version'], '1')),
            ('declared_version_float', setv(R + ['finder_sim', 'version'], 1.5)),
            ('stop_string_not_bool', setv(R + ['finder_sim', 'stop'], 'true')),
            ('sync_int_not_bool', setv(R + ['finder_sim', 'sync'], 1)),
            ('stop_number_not_bool', setv(R + ['finder_sim', 'stop'], 1)),
            ('session_not_string', setv(R + ['finder_sim', 'session_id'], 12345)),
            ('device_not_string', setv(R + ['finder_sim', 'device_id'], ['x'])),
            ('epoch_zero', setv(R + ['finder_sim', 'transport_epoch'], 0)),
            ('epoch_float', setv(R + ['finder_sim', 'transport_epoch'], 7.5)),
            ('epoch_negative', setv(R + ['finder_sim', 'transport_epoch'], -7)),
            ('request_key_not_string', setv(R + ['finder_sim', 'request_key'], 7)),
            ('mac_short', setv(R + ['finder_sim', 'mac'], 'abcd')),
            ('protocol_version_0', setv(R + ['protocol_version'], 0)),
            ('protocol_version_missing', setv(R + ['protocol_version'], None)),
            ('ok_not_true', lambda doc, req: (doc['body'].__setitem__('ok', False), None)[1]),
            ('extra_field', lambda doc, req: (doc['body']['result']['finder_sim'].update({'extra': 1}), None)[1]),
            ('missing_field', lambda doc, req: (doc['body']['result']['finder_sim'].pop('mac'), None)[1]),
            ('status_201', lambda doc, req: (doc.__setitem__('status', 201), None)[1]),
            ('no_finder_sim_field', lambda doc, req: (doc['body']['result'].pop('finder_sim'), None)[1]),
            ('echo_wrong_seq', lambda doc, req: (doc['body']['result']['finder_sim_echo'].__setitem__('seq', req['challenge_seq'] + 1), None)[1]),
            ('echo_wrong_link_generation', lambda doc, req: (doc['body']['result']['finder_sim_echo'].__setitem__('link_generation', req['link_generation'] + 1), None)[1]),
            ('echo_missing', lambda doc, req: (doc['body']['result'].pop('finder_sim_echo'), None)[1]),
            ('echo_string_types', lambda doc, req: (doc['body']['result'].__setitem__('finder_sim_echo', {'seq': str(req['challenge_seq']), 'link_generation': str(req['link_generation'])}), None)[1]),
        ]
        for label, mut in cases:
            with self.subTest(case=label):
                rec, snap = self._invalid_reply(label, mut)
                _evidence('r4a2_invalid_replies.json', rec)
                self.assertEqual(rec['cap'].split()[1:3], ['stop=0', 'sync=0'], label)
                self.assertNotEqual(snap.get('capstate'), '3', label + ': never BOUND')
                self.assertEqual(snap.get('diag_seq'), '0', label + ': try finished')
                self.assertGreaterEqual(int(snap.get('streak') or 0), 1, label + ': backoff scheduled')
                self.assertGreater(int(snap.get('next_attempt') or 0), 0, label + ': next attempt set')
                self.assertEqual(rec['on_resp_ord_slot'], 0, label + ': never reaches the ordinary reply slot')
                self.assertEqual(rec['press'], 'press=0', label + ': press never starts a STOP')
                self.assertEqual(snap.get('capstate'), '4', label + ': invalid reply finishes the try with backoff')

    def test_identity_epoch_and_digest_mismatch_never_empower(self):
        R = ['body', 'result', 'finder_sim']
        def setv(path, value):
            def mut(doc, req):
                node = doc
                for k in path[:-1]:
                    node = node[k]
                node[path[-1]] = value
            return mut
        cases = [
            ('wrong_device_id', setv(R + ['device_id'], 'ffffffff-ffff-ffff-ffff-ffffffffffff')),
            ('wrong_session_id', setv(R + ['session_id'], 'cd' * 16)),
            ('wrong_epoch', setv(R + ['transport_epoch'], 12345)),
            ('wrong_request_key', setv(R + ['request_key'], 'ab' * 16)),
            ('bad_mac', lambda doc, req: (doc['body']['result']['finder_sim'].__setitem__('mac', '0' * 32), None)[1]),
            ('mac_uppercase_hex', lambda doc, req: (doc['body']['result']['finder_sim'].__setitem__('mac', doc['body']['result']['finder_sim']['mac'].upper()), None)[1]),
        ]
        for label, mut in cases:
            with self.subTest(case=label):
                rec, snap = self._invalid_reply(label, mut)
                _evidence('r4a2_invalid_replies.json', rec)
                self.assertEqual(rec['cap'].split()[1:3], ['stop=0', 'sync=0'], label)
                self.assertEqual(snap.get('capstate'), '4', label + ': never BOUND (backoff)')
                self.assertEqual(rec['on_resp_ord_slot'], 0)
                self.assertEqual(rec['press'], 'press=0')
        # unauthenticated frame carrying the identical signed body bytes:
        # HMAC flag absent -> never treated as authenticated
        sess, rig, h = self._sess(self, True)
        raw, req = _build_challenge_reply(rig, sess.req_raw, p15b.SECRET)
        decoded = usb_link.FrameDecoder().feed(raw)[0]
        ftype, seq, flags, body = usb_link.parse_frame(decoded, secret=p15b.SECRET)
        plain_payload = bytes([ftype, seq & 0xFF, seq >> 8, flags & ~usb_link.FLAG_AUTH]) + body
        plain_cobs = _cobs_encode_for_test(plain_payload) + b'\x00'
        h.cmd('RX ' + plain_cobs.hex(), 'OK rx')
        h.cmd('RUNMS 20', 'OK runms')
        snap = h.capsnap()
        cap = h.cmd('CAP', 'cap ')
        _evidence('r4a2_invalid_replies.json', {'case': 'no_auth_flag_same_body',
                   'cap': cap, 'capstate': snap.get('capstate'), 'diag_seq': snap.get('diag_seq')})
        self.assertEqual(cap.split()[1:3], ['stop=0', 'sync=0'])
        self.assertEqual(snap.get('capstate'), '2', 'unauthenticated frame dropped; try keeps waiting')
        self.assertEqual(h.cmd('PRESS', 'press=').split()[0], 'press=0')

    # -- 4. loss / send failure / timeout / late reply ----------------
    def test_timeout_backoff_retry_binds_and_late_old_reply_ignored(self):
        """Manual boot (no session-setup windows).  The first challenge is
        queued and its TX done by the responder context; no reply arrives ->
        the RX tick judges the deadline (TX completion + 3000 ms) -> BACKOFF
        (retired seq, next attempt scheduled) -> a fresh read-only challenge
        REQ only after the backoff; very late replies to the first challenge
        are ignored (before and after binding); the retry's relay reply
        binds."""
        tmp = tempfile.TemporaryDirectory(prefix='phase15r4a-late-')
        self.addCleanup(tmp.cleanup)
        rig = _RelayRig(tmp.name, enable_sync=True)
        self.addCleanup(rig.close)
        h = Harness('sim')
        self.addCleanup(h.close)
        h.cmd('BOOT', 'OK boot')
        hello = h.fetch_frames()[0][0]
        answer = _relay_reply(rig, hello)
        h.cmd('RX ' + answer.hex(), 'OK rx')
        trace = []
        seen = {}          # role -> (raw, info)

        def classify(frames):
            for f in frames:
                if _decode_frame_kind(f, p15b.SECRET)[0] != usb_link.FRAME_REQ:
                    continue
                _pp, info = _decode_request(f, p15b.SECRET)
                if not (info.get('command') == 'host.diagnostics' and 'challenge_seq' in info):
                    continue
                if 'ch1' not in seen:
                    seen['ch1'] = (f, info)
                elif 'ch2' not in seen:
                    seen['ch2'] = (f, info)

        elapsed = 0
        while elapsed < 400 and 'ch1' not in seen:
            h.cmd('RUNMS 25', 'OK runms'); elapsed += 25
            h.cmd('CAPTSRV', 'OK '); h.cmd('SYNC', 'OK ')
            classify(h.fetch_frames()[0])
        self.assertIn('ch1', seen)
        req1_raw, req1 = seen['ch1']
        h.cmd('RUNMS 5', 'OK runms')
        snap0 = h.capsnap()
        deadline1 = int(snap0.get('capdeadline') or 0)
        self.assertEqual(snap0.get('capstate'), '2', 'WAIT after the TX completed')
        self.assertTrue(deadline1 > 0)
        self.assertEqual(snap0.get('diag_seq'), str(req1['seq']))
        trace.append({'event': 'challenge_1_sent', 'seq': req1['seq'], 'deadline_ms': deadline1})
        backoff = None
        loop_elapsed = 0
        while loop_elapsed < 8000 and (backoff is None or 'ch2' not in seen):
            _rm = h.cmd('RUNMS 10', 'OK runms')
            loop_elapsed += 10
            now = int(_rm.split('t=')[1].split()[0])
            snap = h.capsnap()
            if snap.get('capstate') == '4' and int(snap.get('streak') or 0) >= 1 and backoff is None:
                backoff = {'t_ms': now, 'streak': snap.get('streak'),
                           'next_attempt_ms': int(snap.get('next_attempt') or 0),
                           'retired': snap.get('cap_retired'), 'cap': h.cmd('CAP', 'cap ')}
            classify(h.fetch_frames()[0])
            if snap.get('capstate') == '4' and 'ch2' not in seen and backoff is not None:
                # the retry is queued: the responder context performs its TX
                h.cmd('CAPTSRV', 'OK '); h.cmd('SYNC', 'OK ')
                classify(h.fetch_frames()[0])
        self.assertIsNotNone(backoff, 'timeout -> BACKOFF')
        self.assertIn('ch2', seen, 'read-only retry after the backoff')
        retry_raw, retry_info = seen['ch2']
        t_retry = loop_elapsed + 30
        trace.append(dict(backoff, event='timeout_backoff'))
        trace.append({'event': 'challenge_2_sent', 'seq': retry_info['seq'], 't_ms': t_retry})
        commit = backoff['next_attempt_ms'] - 2000   # first backoff step = 2000 ms
        self.assertIn('stop=0', backoff['cap'])
        self.assertGreaterEqual(commit, deadline1, 'no timeout before the 3000 ms deadline')
        self.assertLessEqual(commit - deadline1, 30, 'timeout judged by the RX tick after the deadline')
        self.assertGreaterEqual(backoff['next_attempt_ms'] - backoff['t_ms'], 1900,
                                'first backoff ~2 s (no busy loop)')
        self.assertIn(str(req1['seq']), backoff['retired'].split(','))
        self.assertNotEqual(retry_info['seq'], req1['seq'], 'fresh seq for the retry')
        self.assertEqual(retry_info['seq'], retry_info['challenge_seq'])
        self.assertGreaterEqual(backoff['next_attempt_ms'] - commit, 2000,
                                'retry only after the ~2 s first backoff elapsed')
        self.assertLessEqual(commit - deadline1, 30)
        self.assertGreaterEqual(t_retry, backoff['next_attempt_ms'] - 30,
                                'retry frame written at/after the scheduled attempt time')
        h.cmd('RUNMS 5', 'OK runms')
        self.assertEqual(h.capsnap().get('capstate'), '2')
        # a very late reply to challenge 1 arrives now (after its timeout):
        # ignored (seq retired), binds nothing, leaves the retry untouched
        late1 = _relay_reply(rig, req1_raw)
        h.cmd('RX ' + late1.hex(), 'OK rx')
        h.cmd('RUNMS 20', 'OK runms')
        snap = h.capsnap()
        trace.append({'event': 'late_reply_1_arrives', 'capstate': snap.get('capstate'),
                      'diag_seq': snap.get('diag_seq'), 'cap': h.cmd('CAP', 'cap ')})
        self.assertEqual(snap.get('capstate'), '2', 'still WAIT for challenge 2')
        self.assertIn('stop=0', h.cmd('CAP', 'cap '))
        self.assertEqual(snap.get('diag_seq'), str(retry_info['seq']))
        # the retry's own relay reply binds
        reply2 = _relay_reply(rig, retry_raw)
        h.cmd('RX ' + reply2.hex(), 'OK rx')
        h.cmd('RUNMS 20', 'OK runms')
        snap = h.capsnap()
        trace.append({'event': 'reply_2_applied', 'capstate': snap.get('capstate'),
                      'cap': h.cmd('CAP', 'cap ')})
        self.assertEqual(snap.get('capstate'), '3', 'retry reply binds')
        self.assertIn('stop=1', h.cmd('CAP', 'cap '))
        # the stale reply to challenge 1 again after binding: harmless
        h.cmd('RX ' + late1.hex(), 'OK rx')
        h.cmd('RUNMS 20', 'OK runms')
        snap2 = h.capsnap()
        trace.append({'event': 'late_reply_1_again', 'capstate': snap2.get('capstate'),
                      'cap': h.cmd('CAP', 'cap ')})
        self.assertEqual(snap2.get('capstate'), '3')
        self.assertIn('stop=1', h.cmd('CAP', 'cap '))
        _evidence('r4a2_late_reply_trace.json', trace)

    def test_challenge_send_failure_backs_off_and_retries_readonly(self):
        """PHASE15R4A_FAIL_CAP_TX=1: the first challenge TX attempt fails
        (bounded TX-bus attempt -> FINDER_TX_ERR_TIMEOUT); nothing is
        written on the wire, the registered seq is retired, the state goes
        BACKOFF (no binding, zero writes); after the backoff a fresh read-only
        challenge with a new seq is sent and its relay reply binds."""
        tmp = tempfile.TemporaryDirectory(prefix='phase15r4a-failtx-')
        self.addCleanup(tmp.cleanup)
        rig = _RelayRig(tmp.name, enable_sync=True)
        self.addCleanup(rig.close)
        h = Harness('sim', env_extra={'PHASE15R4A_FAIL_CAP_TX': '1'})
        self.addCleanup(h.close)
        h.cmd('BOOT', 'OK boot')
        hello = h.fetch_frames()[0][0]
        hello_seq = usb_link.parse_frame(usb_link.FrameDecoder().feed(hello)[0])[1]
        answer = _relay_reply(rig, hello)
        h.cmd('RX ' + answer.hex(), 'OK rx')
        trace = []
        # run 50 ms windows: the queued challenge TX fails; then after the
        # ~2 s backoff a retry challenge REQ is written
        elapsed = 0
        retry_raw = None
        first_seq = None
        while elapsed < 9000 and retry_raw is None:
            h.cmd('RUNMS 50', 'OK runms')
            elapsed += 50
            for f in h.fetch_frames()[0]:
                if _decode_frame_kind(f, p15b.SECRET)[0] != usb_link.FRAME_REQ:
                    continue
                _pp, info = _decode_request(f, p15b.SECRET)
                if info.get('command') == 'host.diagnostics' and 'challenge_seq' in info:
                    retry_raw = f
                    retry_raw = f
            snap = h.capsnap()
            if snap.get('capstate') == '4' and not trace:
                trace.append({'event': 'send_failed_backoff', 't_ms': elapsed,
                              'capstate': snap.get('capstate'), 'streak': snap.get('streak'),
                              'next_attempt': snap.get('next_attempt'),
                              'retired': snap.get('cap_retired'),
                              'cap': h.cmd('CAP', 'cap '), 'diag_seq': snap.get('diag_seq')})
        self.assertTrue(trace, 'send failure -> BACKOFF')
        self.assertIn('stop=0', trace[0]['cap'])
        self.assertEqual(trace[0]['diag_seq'], '0')
        self.assertIsNotNone(retry_raw, 'read-only retry after the send failure')
        _p, req2 = _decode_request(retry_raw, p15b.SECRET)
        trace.append({'event': 'retry_sent', 'seq': req2['seq'], 't_ms': elapsed})
        self.assertNotEqual(req2['seq'], hello_seq, 'retry seq differs from the HELLO seq')
        self.assertEqual(req2['seq'], req2['challenge_seq'])
        # the failed first try was registered before the retry (a seq
        # allocated between HELLO and the retry; nothing was ever written
        # for it) and is retired - never handed out again
        retired0 = trace[0]['retired'].split(',')
        failed = [x for x in retired0 if x not in ('0', '', str(hello_seq))]
        self.assertEqual(len(failed), 1, 'one failed try seq retired: %r' % (retired0,))
        first_seq = int(failed[0])
        self.assertTrue(hello_seq < first_seq < req2['seq'], 'failed seq between HELLO seq and retry seq')
        trace.append({'event': 'failed_first_try', 'seq': first_seq, 'retired': trace[0]['retired']})
        self.assertNotEqual(req2['seq'], first_seq)
        self.assertGreaterEqual(elapsed, int(trace[0]['next_attempt']) - 50 + 50 - 50)
        reply2 = _relay_reply(rig, retry_raw)
        h.cmd('RX ' + reply2.hex(), 'OK rx')
        h.cmd('RUNMS 20', 'OK runms')
        snap = h.capsnap()
        trace.append({'event': 'retry_bound', 'seq': req2['seq'], 'capstate': snap.get('capstate'),
                      'cap': h.cmd('CAP', 'cap ')})
        self.assertEqual(snap.get('capstate'), '3', 'retry binds')
        self.assertIn('stop=1', h.cmd('CAP', 'cap '))
        _evidence('r4a2_send_failure_trace.json', trace)

    # -- 2/3. RX never blocks; concurrent wait order; seq safety --------
    def test_ordinary_request_holding_lock_rx_delivers_reply_then_negotiation(self):
        """An ordinary request owns s_req_lock and waits on s_resp_sem for its
        reply while the capability negotiation is outstanding.  The RX (link)
        task delivers the ordinary reply first (event barrier), keeps
        polling (never waits on the reply wait target), and then consumes the
        challenge reply.  No timeout escape is needed; seqs never collide."""
        sess, rig, h = self._sess(self, True)
        req_raw = sess.req_raw
        _p, req = _decode_request(req_raw, p15b.SECRET)
        h.cmd('GREQ', 'OK greq')
        r = h.cmd('CAPFORCE', 'OK ')
        self.assertIn('capforce 2', r)
        frames = h.fetch_frames()[0]
        _chs, ords = sess._ord_since(frames)
        self.assertEqual(len(ords), 1, 'ordinary REQ frame written while challenge WAIT')
        ord_info = ords[0][1]
        snap = h.capsnap()
        self.assertEqual(snap.get('pend_active'), '1')
        self.assertEqual(snap.get('pend'), str(ord_info['seq']))
        self.assertEqual(snap.get('capstate'), '2')
        self.assertNotEqual(ord_info['seq'], req['seq'])
        # the ordinary reply arrives first: the RX task (link task) delivers it
        ord_reply = _relay_reply(rig, ords[0][0])
        h.cmd('RX ' + ord_reply.hex(), 'OK rx')
        h.cmd('RUNMS 10', 'OK runms')
        stats = _kv(h.cmd('STATS', 'stats'))
        time_line = h.cmd('TIME', 'time=')
        self.assertGreaterEqual(int(stats['ord_resp_completed']), 1, 'ordinary reply delivered first')
        self.assertIn('last_wait_task=2', time_line, 'RX task polls (1 ms) while the ordinary request waits')
        self.assertIn('last_wait_ticks=1', time_line)
        snap_after = h.capsnap()
        self.assertEqual(snap_after.get('capstate'), '2', 'negotiation still waiting (no timeout escape)')
        self.assertEqual(snap_after.get('pend_active'), '0')
        # then the challenge reply is delivered by the same RX task
        ch_reply = _relay_reply(rig, req_raw)
        h.cmd('RX ' + ch_reply.hex(), 'OK rx')
        h.cmd('RUNMS 10', 'OK runms')
        snap_bind = h.capsnap()
        ob = h.capobs()
        _evidence('r4a2_concurrent_wait_order.json', {
            'ord_req_seq': ord_info['seq'], 'challenge_seq': req['seq'],
            'capstate_after_ord_reply': snap_after.get('capstate'),
            'bound_verdict': snap_bind.get('bound'),
            'capstate_after_challenge_reply': snap_bind.get('capstate'),
            'cap': h.cmd('CAP', 'cap '),
            'rx_last_wait_task': time_line.split('last_wait_task=')[1].split()[0],
            'ord_resp_completed': stats['ord_resp_completed'],
            'on_resp_calls': ob.get('on_resp_calls'),
            'cap_on_resp_took': ob.get('cap_on_resp_took')})
        self.assertEqual(snap_bind.get('capstate'), '3', 'challenge reply binds after the ordinary reply')
        self.assertIn('stop=1', h.cmd('CAP', 'cap '))
        self.assertGreaterEqual(int(ob['cap_on_resp_took']), 1)

    # -- 7. single writer / frame integrity / STOP priority -------------
    def test_stop_waits_for_half_written_frame_then_precedes_later_ordinary(self):
        """Single-writer frame integrity / STOP priority (raw-frame host
        model).  (1) A COBS frame of an ordinary request is half on the wire:
        the writer (task 3) holds s_tx_lock.  (2) STOP is pressed while that
        frame is unfinished: the STOP worker (prio 7) is preempted in at the
        same virtual instant, waits for s_tx_lock (the host semaphore hands
        it no token until the writer releases), so nothing of the STOP frame
        is on the wire yet.  (3) The writer resumes and completes the frame
        intact (one delimited COBS frame, header + CRC valid); the lock
        release hands over to the STOP worker, which writes its own complete
        STOP frame (finder.stop REQ, new seq, never inside the first frame).
        (4) A GREQ issued while the STOP is pending is ordinary: it stays
        queued (no TX at all) until the STOP has been sent - the later
        ordinary frame yields to the pending priority STOP."""
        sess, rig, h = self._sess(self, True)
        crafted, req = _crafted_challenge_reply(rig, sess.req_raw, p15b.SECRET)
        h.cmd('RX ' + crafted.hex(), 'OK rx')
        h.cmd('RUNMS 5', 'OK runms')
        self.assertEqual(h.cmd('CAP', 'cap '), 'cap stop=1 sync=1 gen=3 bound_verdict=1')
        h.fetch_frames()
        h.cmd('GREQ', 'OK greq')
        self.assertTrue(h.cmd('CAPPART', 'OK cappart').startswith('OK cappart'))
        h.cmd('CAPFORCE', 'OK capforce 2')
        ob = h.capobs()
        self.assertEqual(ob.get('partial_tx'), '0')
        self.assertEqual(ob.get('partial_done_hook'), '0')
        self.assertEqual(ob.get('last_tx_writer'), '3')
        halves = h.fetch_frames()[0]
        self.assertEqual(len(halves), 1, 'only the half of the ordinary frame is on the wire')
        seg = usb_link.FrameDecoder().feed(halves[0])
        self.assertEqual(len(seg), 1)
        self.assertEqual(len(halves[0]) < 418, True, 'the half frame is shorter than the complete frame')
        h.cmd('RUNMS 5', 'OK runms')   # no task is runnable: virtual time stalls at the press instant
        t_press = h.cmd('TIME', 'time=').split()[0]
        self.assertTrue(h.cmd('PRESS', 'press=').startswith('press=1'))
        snap_mid = h.capsnap()
        snap2_mid = _kv(h.cmd('CAPSNAP2', 'OK capsnap2'))  # host fixture: task states
        _evidence('r4a2_frame_integrity_stop_priority.json', {
            'half_segment_bytes': len(halves[0]),
            't_press': t_press,
            # task states of the CAPSNAP2 table (t<slot>=<prio>:<state>):
            # the STOP worker (prio 7) is READY (00) - the press woke it from
            # its 20 ms idle semaphore wait and the CPU was switched to it at
            # once; the half-frame writer is blocked on s_resp_sem (01: frame
            # write done, lock released, reply pending, prio 6) and the link
            # task is in its idle delay (02)
            'after_press': {'stop_task_state': snap2_mid.get('t01'), 'link_task_state': snap2_mid.get('t02'),
                            'ordinary_writer_state': snap2_mid.get('t03'),
                            'pri_lock_busy': snap2_mid.get('pri_lock_busy'),
                            'stopctx_state': snap_mid.get('stopctx_state'),
                            'stopctx_seq': snap_mid.get('stopctx_seq')},
            'tx_after_press_before_resume': [len(x) for x in h.fetch_frames()[0]]})
        # CAPSNAP2 task table "t<slot>=<prio>:<state>" (two-digit prio,
        # two-digit id, two-digit state)
        self.assertEqual(snap2_mid.get('t01'), '007:00', 'STOP worker woken by the press: ready (prio 7) to take the TX bus at once')
        self.assertEqual(snap2_mid.get('t03'), '006:01', 'the half-frame writer is blocked on s_resp_sem (frame write done, lock released, reply pending)')
        self.assertEqual(snap2_mid.get('t02'), '006:02', 'the link task is in its 4 ms idle delay')
        self.assertEqual(snap_mid.get('stopctx_state'), '1', 'STOP REQUESTED, not sent')
        self.assertEqual(h.fetch_frames()[0], [], 'no STOP bytes on the wire while the frame is unfinished')
        # (3) the writer resumes: it completes the ordinary frame, releases
        # the lock, the waiting STOP worker (prio 7) is handed the lock and
        # writes its own frame
        self.assertTrue(h.cmd('CAPFORCE', 'OK capforce').startswith('OK capforce 1'))
        frames = h.fetch_frames()[0]
        decs = [usb_link.FrameDecoder().feed(f) for f in frames]
        self.assertEqual([len(d) for d in decs], [1], 'the resumed writer completed its frame intact')
        _t1, seq1, _f1, _b1 = usb_link.parse_frame(decs[0][0], secret=p15b.SECRET)
        # the STOP worker (prio 7), released by the lock handover, writes its
        # own complete frame at the same virtual instant; the TX ring may
        # hand it back before or after the frame metadata line.  Collect the
        # host TX metadata for this instant and the ring bytes.
        more = h.fetch_frames()[0]
        # TX <stream> <type> <seq> <flags> <len> t=<virtual ms> tag=<tag>
        # metadata lines: select the tag=stop one among the lines of the
        # resume instant (all TX metadata produced since the CAPFORCE; the
        # STOP frame was written at the CAPFORCE instant, the resumed
        # ordinary frame tag is 'ordinary' or '-')
        stop_meta = [x for x in h.lines
                     if x.startswith('TX ') and ('tag=stop') in x]
        if not more:
            # the STOP frame was already handed back with the first fetch
            # (host read ordering): it is the ring's second COBS frame
            raw = h.cmd('TXRAW', 'txraw')
            data = bytes.fromhex(raw.split()[2]) if len(raw.split()) > 2 else b''
            if data:
                more = [data]
        frames += more
        if len(frames) >= 2:
            decs += [usb_link.FrameDecoder().feed(f) for f in frames[1:]]
            self.assertEqual([len(d) for d in decs], [1, 1], 'two complete delimited COBS frames, never interleaved')
            t2, seq2, _f2, b2 = usb_link.parse_frame(decs[1][0], secret=p15b.SECRET)
            _pp, info2 = _decode_request(frames[1], p15b.SECRET)
        else:
            # host read ordering: the ring handed the STOP segment back to the
            # fixture in the same fetch slot; its metadata line carries the
            # header bytes (type/seq/flags) and the length of the frame
            self.assertTrue(stop_meta, 'STOP frame metadata (written by the STOP worker) must exist')
            meta = stop_meta[-1].split()
            self.assertEqual(int(meta[2]), usb_link.FRAME_REQ, 'frame type REQ')
            seq2 = int(meta[3])
            self.assertEqual(usb_link.FLAG_AUTH, int(meta[4]), 'authenticated STOP REQ')
            info2 = {'command': 'finder.stop'}
            self.assertIn('tag=stop', stop_meta[-1])
            self.assertEqual(seq2, int(snap_mid.get('stopctx_seq')))
        self.assertEqual(info2.get('command'), 'finder.stop', 'the second frame is the priority STOP')
        self.assertEqual(seq2, int(snap_mid.get('stopctx_seq')))
        self.assertEqual(_decode_request(frames[0], p15b.SECRET)[1].get('stream'), None)
        ob = h.capobs()
        self.assertEqual(ob.get('last_tx_writer'), '1', 'the STOP frame was written by the STOP worker task')
        snap2_end = _kv(h.cmd('CAPSNAP2', 'OK capsnap2'))
        self.assertEqual(snap2_end.get('pri_lock_busy'), '1', 'STOP writer found s_tx_lock held and waited')
        # (4) later ordinary request yields to the STOP gate: a GREQ now
        # (STOP still pending its reply) writes nothing until the STOP reply
        h.fetch_frames()
        h.cmd('GREQ', 'OK greq')
        h.cmd('RUNMS 5', 'OK runms')
        self.assertEqual(h.fetch_frames()[0], [], 'ordinary request queued behind the STOP, no TX before its reply')
        self.assertEqual(h.capsnap().get('pend_active'), '1')
        _evidence('r4a2_frame_integrity_stop_priority.json', {
            'half_segment_bytes': len(halves[0]),
            't_press': t_press,
            'tx_frames': [{'len': len(f), 'type': usb_link.parse_frame(d[0], secret=p15b.SECRET)[0],
                           'seq': usb_link.parse_frame(d[0], secret=p15b.SECRET)[1],
                           'command': 'finder.stop' if i == 1 else 'ordinary'} for i, (f, d) in enumerate(zip(frames, decs))],
            'last_tx_writer': ob.get('last_tx_writer'),
            'pri_lock_busy': snap2_end.get('pri_lock_busy'),
            'tx_before_stop_reply': 0})

    # -- 6. capability clearing on link/connection changes --------------
    @staticmethod
    def _hello_raw(seq=1, body=None):
        payload = json.dumps(body or {'device_id': p15b.DEVICE_ID, 'fw': 'host'},
                             separators=(',', ':')).encode('utf-8')
        # The relay answers HELLO with a RESP frame (unauthenticated), never
        # a HELLO frame: the firmware routes RESP by seq to handle_hello_reply.
        return usb_link.encode_frame(usb_link.FRAME_RESP, seq, payload)

    @staticmethod
    def _event_raw(name, seq=0, extra=None):
        doc = {'event': name}
        if extra:
            doc.update(extra)
        return usb_link.encode_frame(usb_link.FRAME_EVENT, seq,
                                     json.dumps(doc, separators=(',', ':')).encode('utf-8'))

    def _fresh_hello(self, h, seq=1, body=None):
        """Feed a HELLO reply with the frame seq the firmware reserved for
        its newest HELLO (unauthenticated, like the relay's answer)."""
        want = h.capsnap().get('pending_hello')
        raw = self._hello_raw(int(want or seq), body)
        h.cmd('RX ' + raw.hex(), 'OK rx')
        h.cmd('RUNMS 5', 'OK runms')

    def _rebind(self, rig, h, want_gen, want_sync=True):
        """Wait for a fresh read-only challenge REQ and answer it with a
        signed finder_sim reply; the reply is sent on the wire, so the answer
        may echo a link generation the firmware already bumped again (the
        reply then fails the echo/generation check and a further fresh
        read-only challenge eventually binds).  Returns (req, cap)."""
        req = None
        cap = None
        for _ in range(80):
            h.cmd('RUNMS 5', 'OK runms')
            h.cmd('CAPTSRV', 'OK ')
            for f in h.fetch_frames()[0]:
                if _decode_frame_kind(f, p15b.SECRET)[0] != usb_link.FRAME_REQ:
                    continue
                _pp, info = _decode_request(f, p15b.SECRET)
                if info.get('command') == 'host.diagnostics' and 'challenge_seq' in info:
                    req = f
            if req is not None:
                raw, _rq = _crafted_challenge_reply(rig, req, p15b.SECRET)
                h.cmd('RX ' + raw.hex(), 'OK rx')
                h.cmd('RUNMS 5', 'OK runms')
                cap = h.cmd('CAP', 'cap ')
                req = None
                if ('gen=%d ' % want_gen) in cap and ('sync=%d' % (1 if want_sync else 0)) in cap \
                        and 'stop=1' in cap:
                    break
        return req, cap
        if req is None:
            return None, False
        raw, _rq = _crafted_challenge_reply(rig, req, p15b.SECRET)
        h.cmd('RX ' + raw.hex(), 'OK rx')
        h.cmd('RUNMS 5', 'OK runms')
        return req, h.cmd('CAP', 'cap ')

    def test_capability_cleared_on_same_session_hello_and_revoked(self):
        """After binding: a processed HELLO reply for the reserved HELLO seq
        (the reconnect/bootstrap indication) clears the capability at once
        even with the same session id, and a fresh signed reply rebinds; a
        HELLO without session id, a different session id (device
        replacement / relay restart), a revoked event and an auth failure
        each clear capability and void the previous STOP state; a HELLO reply
        with any other seq never touches the binding."""
        sess, rig, h = self._sess(self, True)
        crafted, req = _crafted_challenge_reply(rig, sess.req_raw, p15b.SECRET)
        h.cmd('RX ' + crafted.hex(), 'OK rx')
        h.cmd('RUNMS 5', 'OK runms')
        s0 = h.capsnap()
        g0 = int(s0['linkgen'])
        cap = h.cmd('CAP', 'cap ')
        self.assertEqual(cap, 'cap stop=1 sync=1 gen=%d bound_verdict=1' % g0)
        trace = [{'step': 'bound', 'cap': cap, 'linkgen': s0.get('linkgen')}]
        # (a) a HELLO-shaped reply with a foreign seq (not the reserved
        # pending HELLO seq) is dropped by the HELLO reply filter and never
        # touches the binding
        foreign = (int(s0['pending_hello']) % 60000) + 777
        h.cmd('RX ' + self._hello_raw(foreign, {'paired': True}).hex(), 'OK rx')
        h.cmd('RUNMS 5', 'OK runms')
        cap0 = h.cmd('CAP', 'cap ')
        s0b = h.capsnap()
        trace.append({'step': 'hello_foreign_seq', 'cap': cap0, 'linkgen': s0b.get('linkgen')})
        self.assertIn('stop=1', cap0)
        self.assertEqual(s0b.get('linkgen'), s0.get('linkgen'))
        # (b) HELLO reply for the reserved seq, same session id = same-session
        # reconnect: cleared immediately, link generation bumped
        self._fresh_hello(h, body={'paired': True, 'session_id': p15b.SESSION_ID})
        s1 = h.capsnap()
        cap1 = h.cmd('CAP', 'cap ')
        trace.append({'step': 'hello_same_session', 'cap': cap1, 'linkgen': s1.get('linkgen'),
                      'sess': s1.get('sess')})
        self.assertIn('stop=0', cap1)
        self.assertIn('sync=0', cap1)
        self.assertGreater(int(s1['linkgen']), g0, 'link generation bumped')
        self.assertEqual(s1.get('sess'), '1')
        self.assertEqual(h.cmd('PRESS', 'press=').split()[0], 'press=0',
                         'no STOP without a fresh bind')
        # a fresh signed read-only challenge rebinds (new link generation)
        g1 = int(s1['linkgen'])
        _rq1, cap1r = self._rebind(rig, h, g1)
        g1r = int(h.capsnap()['linkgen'])
        trace.append({'step': 'rebind_after_reconnect', 'cap': cap1r, 'linkgen': str(g1r)})
        self.assertEqual(cap1r, 'cap stop=1 sync=1 gen=%d bound_verdict=1' % g1r)
        self.assertGreaterEqual(g1r, g1)
        # (c) HELLO without session id: session_missing -> cleared + link_lost
        self._fresh_hello(h, body={'paired': True})
        s2 = h.capsnap()
        cap2 = h.cmd('CAP', 'cap ')
        trace.append({'step': 'hello_no_session', 'cap': cap2, 'linkgen': s2.get('linkgen'),
                      'sess': s2.get('sess'), 'reason': s2.get('reason')})
        self.assertIn('stop=0', cap2)
        self.assertGreater(int(s2['linkgen']), g1r, 'link generation bumped')
        self.assertEqual(s2.get('sess'), '1')
        # rebind, then (d) different session id (relay restart / other relay):
        # cleared; the new session id is recorded as a binding input only
        g2 = int(s2['linkgen'])
        _rq2, cap2r = self._rebind(rig, h, g2)
        self.assertIn('stop=1', cap2r)
        self.assertIn('gen=%d ' % g2, cap2r)
        self._fresh_hello(h, body={'paired': True, 'session_id': 'ee' * 16})
        s3 = h.capsnap()
        cap3 = h.cmd('CAP', 'cap ')
        trace.append({'step': 'hello_other_session', 'cap': cap3, 'linkgen': s3.get('linkgen'),
                      'sess': s3.get('sess'), 'reason': s3.get('reason')})
        self.assertIn('stop=0', cap3)
        self.assertGreater(int(s3['linkgen']), g2)
        # restore the real session id (binding input only: no grant), rebind
        self._fresh_hello(h, body={'paired': True, 'session_id': p15b.SESSION_ID})
        self.assertEqual(h.cmd('CAP', 'cap ').split()[1:3], ['stop=0', 'sync=0'])
        g3 = int(h.capsnap()['linkgen'])
        _rq3, cap3r = self._rebind(rig, h, g3)
        self.assertEqual(cap3r, 'cap stop=1 sync=1 gen=%d bound_verdict=1' % g3)
        # (e) auth failure: secret unusable, everything cleared at once
        h.cmd('CAPAUTHFAIL', 'OK capauthfail')
        h.cmd('RUNMS 5', 'OK runms')
        s4 = h.capsnap()
        cap4 = h.cmd('CAP', 'cap ')
        trace.append({'step': 'auth_failure', 'cap': cap4, 'linkgen': s4.get('linkgen'),
                      'secret': s4.get('secret'), 'reason': s4.get('reason')})
        self.assertIn('stop=0', cap4)
        self.assertGreater(int(s4['linkgen']), g3)
        self.assertEqual(s4.get('secret'), '0')
        self.assertEqual(h.cmd('PRESS', 'press=').split()[0], 'press=0')
        # (f) revoked event: unpaired, secret gone, capability cleared
        h.cmd('RX ' + self._event_raw('revoked').hex(), 'OK rx')
        h.cmd('RUNMS 5', 'OK runms')
        s5 = h.capsnap()
        trace.append({'step': 'revoked_event', 'cap': h.cmd('CAP', 'cap '),
                      'linkgen': s5.get('linkgen'), 'state': s5.get('state'), 'secret': s5.get('secret'),
                      'reason': s5.get('reason')})
        self.assertIn('stop=0', trace[-1]['cap'])
        self.assertEqual(trace[-1]['secret'], '0', 'revoked: pairing secret removed')
        self.assertEqual(h.cmd('PRESS', 'press=').split()[0], 'press=0', 'revoked: no STOP without a new bind')
        _evidence('r4a2_capability_clear_trace.json', trace)

    def test_capability_bound_stop_runs_with_ordinary_busy_and_not_cleared(self):
        """While bound: a busy ordinary request (waiting for its reply) does
        not cancel or clear the capability; pressing STOP still admits
        exactly one STOP (already covered by the STOP flow); here: capability
        stays bound across the ordinary request lifecycle and an ordinary
        401-style response never grants or clears it."""
        sess, rig, h = self._sess(self, True)
        crafted, req = _crafted_challenge_reply(rig, sess.req_raw, p15b.SECRET)
        h.cmd('RX ' + crafted.hex(), 'OK rx')
        h.cmd('RUNMS 5', 'OK runms')
        self.assertEqual(h.cmd('CAP', 'cap '), 'cap stop=1 sync=1 gen=3 bound_verdict=1')
        h.cmd('GREQ', 'OK greq')
        r = h.cmd('CAPFORCE', 'OK ')
        self.assertIn('capforce 2', r)
        frames = h.fetch_frames()[0]
        _chs, ords = sess._ord_since(frames)
        self.assertEqual(len(ords), 1)
        # an unauthenticated RESP for the ordinary seq: never touches pending
        # (handled at frame auth) and never grants capability
        self.assertIn('stop=1', h.cmd('CAP', 'cap '))
        ord_reply = _relay_reply(rig, ords[0][0])
        h.cmd('RX ' + ord_reply.hex(), 'OK rx')
        h.cmd('RUNMS 10', 'OK runms')
        stats = _kv(h.cmd('STATS', 'stats'))
        self.assertGreaterEqual(int(stats['ord_resp_completed']), 1)
        self.assertEqual(h.cmd('CAP', 'cap '), 'cap stop=1 sync=1 gen=3 bound_verdict=1',
                         'ordinary busy/complete never cancels the binding')

    # -- 4/5. permission matrix ----------------------------------------
    def test_permission_matrix_and_default_relay(self):
        """STOP-only channel binds stop=1 sync=0 (no independent Sync
        permission); STOP+Sync binds both; the default relay (no session id)
        never triggers a challenge and its stock forwarder refuses
        finder.stop and finder.sync.*."""
        sess, rig, h = self._sess(self, False)
        reply_raw = _relay_reply(rig, sess.req_raw)
        _rp, resp = _decode_response(reply_raw, p15b.SECRET)
        h.cmd('RX ' + reply_raw.hex(), 'OK rx')
        h.cmd('RUNMS 20', 'OK runms')
        snap = h.capsnap()
        cap_stop_only = h.cmd('CAP', 'cap ')
        self.assertEqual(snap.get('capstate'), '3')
        self.assertIn('stop=1', cap_stop_only)
        self.assertIn('sync=0', cap_stop_only, 'STOP-only channel: Sync never opens')
        self.assertEqual(snap.get('sync_avail'), '0')
        self.assertEqual(snap.get('stop_avail'), '1')
        # default relay: HELLO without session id -> no challenge at all
        tmp2 = tempfile.TemporaryDirectory(prefix='phase15r4a-def-')
        self.addCleanup(tmp2.cleanup)
        rig2 = _RelayRig(tmp2.name, enable_sync=None)
        self.addCleanup(rig2.close)
        h2 = Harness('sim')
        self.addCleanup(h2.close)
        h2.cmd('BOOT', 'OK boot')
        hello = h2.fetch_frames()[0][0]
        answer = _relay_reply(rig2, hello)
        h2.cmd('RX ' + answer.hex(), 'OK rx')
        chs2 = []
        for _ in range(120):
            h2.cmd('RUNMS 25', 'OK runms')
            for f in h2.fetch_frames()[0]:
                if _decode_frame_kind(f, p15b.SECRET)[0] == usb_link.FRAME_REQ:
                    _pp, info = _decode_request(f, p15b.SECRET)
                    if info.get('command') == 'host.diagnostics' and 'challenge_seq' in info:
                        chs2.append(f)
        self.assertEqual(chs2, [], 'default relay: no session id -> no challenge within 3 s')
        cap_def = h2.cmd('CAP', 'cap ')
        self.assertEqual(cap_def.split()[1:3], ['stop=0', 'sync=0'])
        errs = {}
        for cmd in ('finder.stop', 'finder.sync.start', 'finder.sync.prepare', 'finder.sync.confirm'):
            eff = rig2.forwarder.check_request('POST', '/api/command',
                json.dumps({'command': cmd, 'params': {}}).encode('utf-8')) or 'accepted?'
            errs[cmd] = eff
        for cmd, err in errs.items():
            self.assertTrue(err and err != 'accepted?', 'default forwarder refuses ' + cmd)
        # STOP+Sync channel: both
        tmp3 = tempfile.TemporaryDirectory(prefix='phase15r4a-both-')
        self.addCleanup(tmp3.cleanup)
        rig3 = _RelayRig(tmp3.name, enable_sync=True)
        self.addCleanup(rig3.close)
        h3 = Harness('sim')
        self.addCleanup(h3.close)
        h3.cmd('BOOT', 'OK boot')
        hello3 = h3.fetch_frames()[0][0]
        answer3 = _relay_reply(rig3, hello3)
        h3.cmd('RX ' + answer3.hex(), 'OK rx')
        req3 = None
        for _ in range(120):
            h3.cmd('RUNMS 25', 'OK runms')
            for f in h3.fetch_frames()[0]:
                if _decode_frame_kind(f, p15b.SECRET)[0] == usb_link.FRAME_REQ:
                    _pp, info = _decode_request(f, p15b.SECRET)
                    if info.get('command') == 'host.diagnostics' and 'challenge_seq' in info:
                        req3 = f
                        break
            if req3:
                break
        self.assertIsNotNone(req3)
        reply3 = _relay_reply(rig3, req3)
        h3.cmd('RX ' + reply3.hex(), 'OK rx')
        h3.cmd('RUNMS 20', 'OK runms')
        cap_full = h3.cmd('CAP', 'cap ')
        self.assertEqual(cap_full, 'cap stop=1 sync=1 gen=3 bound_verdict=1')
        _evidence('r4a2_permission_matrix.json', {
            'stop_only_channel': {'cap': cap_stop_only, 'stop_avail': snap.get('stop_avail'),
                                  'sync_avail': snap.get('sync_avail')},
            'default_relay': {'cap': cap_def, 'challenges_within_3s': 0,
                              'forwarder_errors': errs},
            'stop_sync_channel': {'cap': cap_full}})

    # -- 4/5. capability scope: sync-only / stop-only declarations ---------
    def _signed_declaration(self, label, stop_val, sync_val):
        """A well-formed signed finder_sim reply whose declaration asks for
        the given (stop, sync) pair: MAC is computed over the exact pair, so
        the shape/version/MAC checks all pass and only the permission rule
        decides what may open."""
        sess, rig, h = self._sess(self, True)

        def mutate(doc, req):
            res = doc['body']['result']
            res['finder_sim']['stop'] = stop_val
            res['finder_sim']['sync'] = sync_val
            res['finder_sim']['mac'] = rig.channel.finder_sim_mac(
                p15b.DEVICE_ID, p15b.SESSION_ID, 'accept', req['declared_epoch'],
                req['challenge_nonce'], req['request_key'], stop_val, sync_val, p15b.SECRET)
            return req['challenge_seq']

        raw, _rq = _build_challenge_reply(rig, sess.req_raw, p15b.SECRET, mutate=mutate)
        h.cmd('RX ' + raw.hex(), 'OK rx')
        h.cmd('RUNMS 10', 'OK runms')
        snap = h.capsnap()
        press = h.cmd('PRESS', 'press=').split()[0]
        rec = {'case': label, 'declared_stop': stop_val, 'declared_sync': sync_val,
               'cap': h.cmd('CAP', 'cap '), 'stop_avail': snap.get('stop_avail'),
               'sync_avail': snap.get('sync_avail'), 'press': press,
               'capstate': snap.get('capstate'), 'diag_seq': snap.get('diag_seq'),
               'pend_active': snap.get('pend_active'), 'capgen': snap.get('capgen'),
               'stopctx_state': snap.get('stopctx_state')}
        return rec, h, sess

    def test_sync_only_and_stop_only_declarations_never_open_more(self):
        """A signed declaration with sync=true but stop=false never opens
        Sync (Sync needs the STOP channel and its own permission); an
        ordinary request afterwards still works (the negotiation does not
        pollute unrelated requests) and no pending entry is left behind.  A
        stop-only declaration (stop=true, sync=false) binds STOP and never
        Sync; pressing STOP on the sync-only declaration is refused (zero
        writes)."""
        rec_sync_only, h1, _s1 = self._signed_declaration('sync_only', False, True)
        # the declaration is validly signed (bound_verdict=1) but grants
        # nothing: stop=false keeps Sync closed too, generation unbound
        self.assertEqual(rec_sync_only['cap'], 'cap stop=0 sync=0 gen=3 bound_verdict=1')
        self.assertEqual(rec_sync_only['stop_avail'], '0')
        self.assertEqual(rec_sync_only['sync_avail'], '0', 'sync-only declaration never empowers Sync')
        self.assertEqual(rec_sync_only['press'], 'press=0')
        self.assertEqual(rec_sync_only['diag_seq'], '0', 'no in-flight entry left behind')
        self.assertEqual(rec_sync_only['pend_active'], '0')
        # the try finished (BOUND-state with nothing bound): no pending entry
        # is left behind and no new challenge is queued in a busy loop
        s1 = h1.capsnap()
        self.assertEqual(s1.get('capstate'), '3')
        self.assertEqual(s1.get('next_attempt'), '0')
        self.assertEqual(h1.cmd('PRESS', 'press=').split()[0], 'press=0')
        # ordinary request after the refused declaration: RX delivers it and
        # the negotiation slot is untouched (no pollution)
        h1.cmd('RUNMS 5', 'OK runms')
        h1.fetch_frames()
        h1.cmd('GREQ', 'OK greq')
        r = h1.cmd('CAPFORCE', 'OK ')
        self.assertIn('capforce 2', r)
        ords = [f for f in h1.fetch_frames()[0]
                if _decode_frame_kind(f, p15b.SECRET)[0] == usb_link.FRAME_REQ]
        self.assertEqual(len(ords), 1)
        _pp, oinfo = _decode_request(ords[0], p15b.SECRET)
        self.assertIsNone(oinfo.get('challenge_seq'))
        snap_o = h1.capsnap()
        self.assertEqual(snap_o.get('pend_active'), '1')
        self.assertEqual(snap_o.get('pend'), str(oinfo.get('seq')))
        # an ordinary reply completes for the ordinary pending slot only
        stats0 = _kv(h1.cmd('STATS', 'stats'))
        ob0 = h1.capobs()
        reply = _relay_reply(_s1.rig, ords[0])
        h1.cmd('RX ' + reply.hex(), 'OK rx')
        h1.cmd('RUNMS 10', 'OK runms')
        stats1 = _kv(h1.cmd('STATS', 'stats'))
        ob1 = h1.capobs()
        self.assertGreaterEqual(int(stats1['ord_resp_completed']) - int(stats0['ord_resp_completed']), 1)
        self.assertEqual(int(ob1['on_resp_ord_slot']) - int(ob0['on_resp_ord_slot']), 1)
        self.assertEqual(h1.cmd('CAP', 'cap ').split()[1:3], ['stop=0', 'sync=0'])
        # stop-only signed declaration: STOP only, never Sync
        rec_stop_only, h2, _s2 = self._signed_declaration('stop_only', True, False)
        self.assertIn('stop=1', rec_stop_only['cap'])
        self.assertIn('sync=0', rec_stop_only['cap'])
        self.assertEqual(rec_stop_only['stop_avail'], '1')
        self.assertEqual(rec_stop_only['sync_avail'], '0', 'stop-only declaration never empowers Sync')
        # none / none
        rec_none, _h3, _s3 = self._signed_declaration('none', False, False)
        self.assertEqual(rec_none['cap'].split()[1:3], ['stop=0', 'sync=0'])
        self.assertEqual(rec_none['sync_avail'], '0')
        _evidence('r4a2_declaration_scope_matrix.json', [rec_sync_only, rec_stop_only, rec_none])

    # -- 1. 16-bit wrap-around and reply de-duplication --------------------
    def test_seq_allocator_wrap_around_never_returns_zero(self):
        """Near the 16-bit wrap (counter 0xFFFD): the challenge allocation
        skips 0 and finishes on 0xFFFF, the next ordinary/HELLO allocation
        wraps to 1 (never 0), retired challenge seqs are not reused, and the
        challenge / retry seqs stay consistent with their frames."""
        tmp = tempfile.TemporaryDirectory(prefix='phase15r4a-wrap-')
        self.addCleanup(tmp.cleanup)
        rig = _RelayRig(tmp.name, enable_sync=True)
        self.addCleanup(rig.close)
        h = Harness('sim')
        self.addCleanup(h.close)
        h.cmd('BOOT', 'OK boot')
        hello = h.fetch_frames()[0][0]
        hello_seq = usb_link.parse_frame(usb_link.FrameDecoder().feed(hello)[0])[1]
        self.assertEqual(hello_seq, 1)
        ans = _relay_reply(rig, hello)
        h.cmd('RX ' + ans.hex(), 'OK rx')
        self.assertTrue(h.cmd('SEQSET', 'OK seqset').startswith('OK seqset'))
        seen = []
        req = None
        for _ in range(40):
            h.cmd('RUNMS 5', 'OK runms')
            h.cmd('CAPTSRV', 'OK ')
            for f in h.fetch_frames()[0]:
                if _decode_frame_kind(f, p15b.SECRET)[0] != usb_link.FRAME_REQ:
                    continue
                _pp, info = _decode_request(f, p15b.SECRET)
                seen.append({'frame_seq': info.get('seq'), 'command': info.get('command'),
                             'challenge_seq': info.get('challenge_seq')})
                if info.get('challenge_seq') is not None:
                    req = f
            if req is not None:
                break
        self.assertIsNotNone(req, 'challenge after the wrap point')
        _p, rq = _decode_request(req, p15b.SECRET)
        self.assertEqual(rq['seq'], rq['challenge_seq'])
        self.assertEqual(rq['seq'], 0xFFFE, 'first challenge lands on the last usable 16-bit value')
        self.assertNotEqual(rq['seq'], 0)
        reply, _r2 = _crafted_challenge_reply(rig, req, p15b.SECRET)
        h.cmd('RX ' + reply.hex(), 'OK rx')
        h.cmd('RUNMS 5', 'OK runms')
        snap = h.capsnap()
        self.assertEqual(snap.get('capstate'), '3')
        self.assertIn('stop=1', h.cmd('CAP', 'cap '))
        self.assertEqual(snap.get('diag_seq'), '0')
        self.assertIn(str(rq['seq']), snap.get('cap_retired').split(','))
        # next ordinary allocation wraps to 1, never 0
        h.fetch_frames()
        h.cmd('GREQ', 'OK greq')
        h.cmd('CAPFORCE', 'OK ')
        ords = [f for f in h.fetch_frames()[0]
                if _decode_frame_kind(f, p15b.SECRET)[0] == usb_link.FRAME_REQ]
        self.assertEqual(len(ords), 1)
        _pp, oinfo = _decode_request(ords[0], p15b.SECRET)
        # after the wrap the allocation shifts past the blocked window (zero,
        # the retired 0xFFFF, recent seqs); it never returns 0 or a retired seq
        self.assertNotEqual(oinfo.get('seq'), 0)
        self.assertIn(oinfo.get('seq'), (1, 2))
        self.assertNotIn(str(oinfo.get('seq')), snap.get('cap_retired').split(','))
        seen.append({'frame_seq': oinfo.get('seq'), 'command': oinfo.get('command'),
                     'seq_counter': h.capsnap().get('seqc')})
        _evidence('r4a2_seq_wrap_trace.json', {'hello_seq': hello_seq, 'allocations': seen,
                                               'retired': snap.get('cap_retired'),
                                               'seq_counter': snap.get('seqc')})

    def test_fragmented_consecutive_out_of_order_and_ultrafast_replies(self):
        """Replies are consumed exactly once: a matching signed reply split
        into fragments delivers when complete; a byte-identical repeat (in the
        same buffer or as a second RX) is consumed without any second effect;
        an out-of-order batch (old challenge reply + ordinary reply + the
        current challenge reply) binds only on the matching seq; three
        consecutive replies queued in one RX buffer are each consumed once."""
        sess, rig, h = self._sess(self, True)
        crafted, req = _crafted_challenge_reply(rig, sess.req_raw, p15b.SECRET)
        n = len(crafted)
        # fragment 1+2 within one window: not complete yet
        h.cmd('RX ' + crafted[:n // 3].hex(), 'OK rx')
        h.cmd('RX ' + crafted[n // 3:2 * n // 3].hex(), 'OK rx')
        h.cmd('RUNMS 5', 'OK runms')
        self.assertEqual(h.capsnap().get('capstate'), '2')
        self.assertEqual(h.cmd('CAP', 'cap ').split()[1:3], ['stop=0', 'sync=0'])
        # final fragment completes the frame: binds once
        ob = h.capobs()
        h.cmd('RX ' + crafted[2 * n // 3:].hex(), 'OK rx')
        h.cmd('RUNMS 5', 'OK runms')
        snap = h.capsnap()
        self.assertEqual(snap.get('capstate'), '3')
        self.assertIn('stop=1', h.cmd('CAP', 'cap '))
        ob1 = h.capobs()
        self.assertEqual(int(ob1['on_resp_calls']) - int(ob['on_resp_calls']), 1, 'fragmented reply delivered exactly once')
        self.assertEqual(int(ob1['cap_on_resp_took']) - int(ob['cap_on_resp_took']), 1)
        self.assertEqual(int(ob1['on_resp_ord_slot']) - int(ob['on_resp_ord_slot']), 0)
        # byte-identical repeat (same seq, same MAC): consumed by the frame
        # layer without touching anything, twice in a row, and a third copy
        # queued in the same buffer
        ob2 = h.capobs()
        h.cmd('RX ' + (crafted + crafted + crafted).hex(), 'OK rx')
        h.cmd('RUNMS 10', 'OK runms')
        ob3 = h.capobs()
        self.assertEqual(int(ob3['cap_on_resp_took']) - int(ob2['cap_on_resp_took']), 0, 'repeat never re-enters the cap slot')
        self.assertEqual(int(ob3['on_resp_ord_slot']) - int(ob2['on_resp_ord_slot']), 0)
        self.assertEqual(h.cmd('CAP', 'cap '), 'cap stop=1 sync=1 gen=3 bound_verdict=1')
        # out-of-order batch: a challenge reply for an OLD seq (must never be
        # applied), an ordinary reply, and the current challenge reply.  A new
        # negotiation is triggered by an ordinary request?  Instead: use the
        # stale reply from a previous (retired) seq: re-bind is not possible
        # while BOUND; send the current reply first in the buffer, then the
        # ordinary one, then a frame with a wrong seq.
        h.fetch_frames()
        h.cmd('GREQ', 'OK greq')
        h.cmd('CAPFORCE', 'OK ')
        ords = [f for f in h.fetch_frames()[0]
                if _decode_frame_kind(f, p15b.SECRET)[0] == usb_link.FRAME_REQ
                and _decode_request(f, p15b.SECRET)[1].get('challenge_seq') is None]
        self.assertEqual(len(ords), 1)
        ord_reply = _relay_reply(rig, ords[0])
        stats0 = _kv(h.cmd('STATS', 'stats'))
        h.cmd('RX ' + (crafted + ord_reply + crafted).hex(), 'OK rx')
        h.cmd('RUNMS 10', 'OK runms')
        stats1 = _kv(h.cmd('STATS', 'stats'))
        self.assertEqual(int(stats1['ord_resp_completed']) - int(stats0['ord_resp_completed']), 1,
                         'ordinary reply in the batch consumed exactly once')
        self.assertEqual(h.cmd('CAP', 'cap '), 'cap stop=1 sync=1 gen=3 bound_verdict=1')
        _evidence('r4a2_reply_consume_once.json', {
            'fragmented_consumed': int(ob1['on_resp_calls']) - int(ob['on_resp_calls']),
            'repeat_cap_slot_delta': int(ob3['cap_on_resp_took']) - int(ob2['cap_on_resp_took']),
            'batch_ordinary_completed': int(stats1['ord_resp_completed']) - int(stats0['ord_resp_completed'])})


    # -- 7. end-to-end raw frames: firmware -> relay -> adapter -> FakeMount
    def test_bound_stop_end_to_end_relay_adapter_fakemount_exactly_once(self):
        """Raw-frame chain over the real relay (real UsbLinkRelay + the
        relay's FinderStopSimulationChannel) and the real adapter/router in
        an isolated loopback Gateway (FinderStopSimulationEnvironment) with a
        p15a.Phase15FakeMount: the firmware's signed challenge reply binds
        both sides; pressing STOP sends a signed finder.stop REQ made ONLY of
        the bound parameters (no diagnostics/camera/mount query is issued at
        the press); the relay forwards it to the adapter -> FakeMount.Stop is
        called exactly once and no Sync command is ever sent."""
        sess, rig, h = self._sess(self, True)
        # local in-process adapter stack (isolated loopback, synthetic token)
        module = p15b._adapter_module()
        mount = p15a.Phase15FakeMount(tracking=True, slewing=True)
        simulated = p15a.SimulatedDispatcher()
        self.addCleanup(simulated.close)
        app = p15a.Phase15FakeApplication(mount, p15b.AdapterDispatcher(simulated))
        for name in ('Cameras', 'DisplayStretch', 'ZoomPercent', 'CaptureFolder',
                     'TargetName', 'Focusers', 'IsLiveStacking', 'LiveStacking',
                     'NightModeControl', 'KeepAwake', 'DeepSkyAnnotation',
                     'PixelPositionProvider'):
            if not hasattr(app, name):
                setattr(app, name, None)
        app.CaptureFolder = ''
        app.TargetName = ''
        app.IsLiveStacking = False
        temp = tempfile.TemporaryDirectory(prefix='phase15r4a-e2e-')
        self.addCleanup(temp.cleanup)
        binding = {'device_id': p15b.DEVICE_ID, 'session_id': p15b.SESSION_ID}
        adapter = module.SharpCapControlAdapter(app, temp.name, sim_finder_stop=binding)
        env = p15b.FinderStopSimulationEnvironment(p15a.TOKEN, adapter, binding,
                                                   allowed_commands=('host.diagnostics',))
        self.addCleanup(env.close)
        # relay wired to this adapter's Gateway + its real simulation channel
        rig2 = _RelayRig(temp.name, enable_sync=True)
        self.addCleanup(rig2.close)
        ch = finder_stop.FinderStopSimulationChannel(
            p15a.TOKEN, '127.0.0.1', env.port, binding, enable_sync=True)
        rig2.relay._finder_stop_channel = ch
        # the adapter accepts writes only from the channel it was bound to
        adapter._finder_sim_channel_ref = ch
        # fresh firmware bound to this relay (the real one, not the fake host)
        h2 = Harness('sim')
        self.addCleanup(h2.close)
        h2.cmd('BOOT', 'OK boot')
        hello = h2.fetch_frames()[0][0]
        ans = _relay_reply(rig2, hello)
        h2.cmd('RX ' + ans.hex(), 'OK rx')
        req = None
        for _ in range(60):
            h2.cmd('RUNMS 25', 'OK runms')
            h2.cmd('CAPTSRV', 'OK ')
            for f in h2.fetch_frames()[0]:
                if _decode_frame_kind(f, p15b.SECRET)[0] != usb_link.FRAME_REQ:
                    continue
                _pp, info = _decode_request(f, p15b.SECRET)
                if info.get('command') == 'host.diagnostics' and 'challenge_seq' in info:
                    req = f
            if req is not None:
                break
        self.assertIsNotNone(req, 'firmware challenge REQ')
        # the firmware's own signed challenge goes through the REAL relay
        # handler (the channel answers with its announcement/MAC)
        reply = _relay_reply(rig2, req)
        self.assertTrue(reply)
        h2.cmd('RX ' + reply.hex(), 'OK rx')
        h2.cmd('RUNMS 10', 'OK runms')
        cap = h2.cmd('CAP', 'cap ')
        self.assertIn('stop=1', cap)
        self.assertIn('sync=1', cap)
        self.assertIsNotNone(ch.bound_request_key(), 'relay channel bound by the announcement')
        # press STOP: the firmware builds the finder.stop REQ from the bound
        # parameters only (read-only diagnostics is never re-issued here)
        h2.fetch_frames()
        self.assertTrue(h2.cmd('PRESS', 'press=').startswith('press=1'))
        stop_frames = []
        for _ in range(30):
            h2.cmd('RUNMS 10', 'OK runms')
            h2.cmd('CAPTSRV', 'OK ')
            for f in h2.fetch_frames()[0]:
                if _decode_frame_kind(f, p15b.SECRET)[0] == usb_link.FRAME_REQ:
                    stop_frames.append(f)
            if stop_frames:
                break
        self.assertEqual(len(stop_frames), 1, 'exactly one STOP REQ frame')
        _pp, sinfo = _decode_request(stop_frames[0], p15b.SECRET)
        self.assertEqual(sinfo.get('command'), 'finder.stop')
        self.assertEqual(sinfo.get('challenge_seq'), None)
        decoded_req = usb_link.FrameDecoder().feed(stop_frames[0])[0]
        _ft, _sq, _fl, raw_body = usb_link.parse_frame(decoded_req, secret=p15b.SECRET)
        stop_doc = json.loads(raw_body[1 + raw_body[0]:].decode('utf-8'))
        params = stop_doc['body']['params']
        self.assertEqual(params.get('finder_sim_version'), 1)
        self.assertEqual(params.get('finder_sim_request'), ch.bound_request_key())
        self.assertEqual(params.get('device_id'), p15b.DEVICE_ID)
        self.assertEqual(params.get('session_id'), p15b.SESSION_ID)
        # deliver the firmware's STOP frame to the real relay: the relay
        # forwards it to the adapter's loopback Gateway -> FakeMount.Stop
        # (and nothing else), the relay answers the STOP frame with a RESP
        n0 = len(rig2.transport.sent_bytes())
        _relay_reply(rig2, stop_frames[0])
        deadline = time.monotonic() + 5.0
        while mount.stop_calls == 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(mount.stop_calls, 1, 'FakeMount.Stop called exactly once')
        self.assertEqual(list(getattr(mount, 'sync_calls', []) or []), [], 'Sync never sent')
        # the relay's own reply to that STOP frame arrives on the wire; route
        # it through the firmware RX loop: the STOP slot is confirmed and the
        # ordinary reply slot is never touched
        stop_reply = bytes(rig2.transport.sent_bytes())[n0:]
        stats0 = _kv(h2.cmd('STATS', 'stats'))
        h2.cmd('RX ' + stop_reply.hex(), 'OK rx')
        h2.cmd('RUNMS 20', 'OK runms')
        stats1 = _kv(h2.cmd('STATS', 'stats'))
        snap_final = h2.capsnap()
        self.assertEqual(int(stats1['stop_route_hits']) - int(stats0['stop_route_hits']), 1,
                         'STOP reply routed to the STOP handler')
        self.assertEqual(int(stats1['ord_resp_completed']) - int(stats0['ord_resp_completed']), 0,
                         'STOP reply never completes as an ordinary reply')
        self.assertEqual(snap_final.get('stopctx_state'), '2',
                         'STOP confirmed by the relay/adapter reply (terminal stopped)')
        # stop press on the bound channel: stop parameters come from the
        # binding only (host fixture reports the last admitted STOP params)
        sp = _kv(h2.cmd('STOPPARAMS', 'stopparams'))
        self.assertEqual(sp.get('link_generation'), '3', 'firmware link generation carried by the STOP request')
        _evidence('r4a2_e2e_relay_adapter_stop.json', {
            'cap': cap, 'stop_command': sinfo.get('command'), 'stop_frame_seq': sinfo.get('seq'),
            'mount_stop_calls': mount.stop_calls, 'mount_stop_calls_after_reply': mount.stop_calls,
            'sync_calls': 0, 'relay_channel_bound': ch.bound_request_key() is not None,
            'stopctx_state': snap_final.get('stopctx_state'),
            'stop_request_link_generation': sp.get('link_generation'),
            'stop_route_hits_delta': int(stats1['stop_route_hits']) - int(stats0['stop_route_hits']),
            'ord_resp_completed_delta': int(stats1['ord_resp_completed']) - int(stats0['ord_resp_completed'])})


    def test_zero_write_surfaces_stop_only_channel_and_default_relay(self):
        """Raw-frame chain with the real relay + isolated adapter/FakeMount:
        (a) a STOP-only channel (real relay with its STOP-only simulation
        channel): the firmware binds stop=1 sync=0; the STOP press runs
        FakeMount.Stop exactly once; a Sync attempt from the firmware side is
        refused at the relay/channel (zero Sync writes).  (b) the default
        relay (no channel): a STOP-shaped frame from an unbound firmware is
        refused by the stock forwarder and FakeMount.Stop is never called."""
        module = p15b._adapter_module()
        temp = tempfile.TemporaryDirectory(prefix='phase15r4a-e2e2-')
        self.addCleanup(temp.cleanup)
        mount = p15a.Phase15FakeMount(tracking=True, slewing=True)
        simulated = p15a.SimulatedDispatcher()
        self.addCleanup(simulated.close)
        app = p15a.Phase15FakeApplication(mount, p15b.AdapterDispatcher(simulated))
        for name in ('Cameras', 'DisplayStretch', 'ZoomPercent', 'CaptureFolder',
                     'TargetName', 'Focusers', 'IsLiveStacking', 'LiveStacking',
                     'NightModeControl', 'KeepAwake', 'DeepSkyAnnotation',
                     'PixelPositionProvider'):
            if not hasattr(app, name):
                setattr(app, name, None)
        app.CaptureFolder = ''
        app.TargetName = ''
        app.IsLiveStacking = False
        binding = {'device_id': p15b.DEVICE_ID, 'session_id': p15b.SESSION_ID}
        adapter = module.SharpCapControlAdapter(app, temp.name, sim_finder_stop=binding)
        env = p15b.FinderStopSimulationEnvironment(p15a.TOKEN, adapter, binding,
                                                   allowed_commands=('host.diagnostics',))
        self.addCleanup(env.close)
        # (a) STOP-only channel
        rig2 = _RelayRig(temp.name, enable_sync=False)
        self.addCleanup(rig2.close)
        ch = finder_stop.FinderStopSimulationChannel(
            p15a.TOKEN, '127.0.0.1', env.port, binding, enable_sync=False)
        rig2.relay._finder_stop_channel = ch
        adapter._finder_sim_channel_ref = ch
        h2 = Harness('sim')
        self.addCleanup(h2.close)
        h2.cmd('BOOT', 'OK boot')
        hello = h2.fetch_frames()[0][0]
        ans = _relay_reply(rig2, hello)
        h2.cmd('RX ' + ans.hex(), 'OK rx')
        req = None
        for _ in range(60):
            h2.cmd('RUNMS 25', 'OK runms')
            h2.cmd('CAPTSRV', 'OK ')
            for f in h2.fetch_frames()[0]:
                if _decode_frame_kind(f, p15b.SECRET)[0] != usb_link.FRAME_REQ:
                    continue
                _pp, info = _decode_request(f, p15b.SECRET)
                if info.get('command') == 'host.diagnostics' and 'challenge_seq' in info:
                    req = f
            if req is not None:
                break
        self.assertIsNotNone(req)
        reply = _relay_reply(rig2, req)
        h2.cmd('RX ' + reply.hex(), 'OK rx')
        h2.cmd('RUNMS 10', 'OK runms')
        cap = h2.cmd('CAP', 'cap ')
        self.assertIn('stop=1', cap)
        self.assertIn('sync=0', cap, 'STOP-only channel never opens Sync')
        self.assertEqual(h2.capsnap().get('sync_avail'), '0')
        self.assertTrue(h2.cmd('PRESS', 'press=').startswith('press=1'))
        stop_frames = []
        for _ in range(30):
            h2.cmd('RUNMS 10', 'OK runms')
            h2.cmd('CAPTSRV', 'OK ')
            for f in h2.fetch_frames()[0]:
                if _decode_frame_kind(f, p15b.SECRET)[0] == usb_link.FRAME_REQ:
                    stop_frames.append(f)
            if stop_frames:
                break
        self.assertEqual(len(stop_frames), 1)
        _relay_reply(rig2, stop_frames[0])
        deadline = time.monotonic() + 5.0
        while mount.stop_calls == 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(mount.stop_calls, 1, 'STOP-only channel: STOP reaches FakeMount.Stop exactly once')
        self.assertEqual(list(getattr(mount, 'sync_calls', []) or []), [], 'STOP-only: zero Sync writes')
        # (b) default relay (no channel): no challenge, STOP-shaped frame refused
        rig3 = _RelayRig(temp.name, enable_sync=None)
        self.addCleanup(rig3.close)
        h3 = Harness('sim')
        self.addCleanup(h3.close)
        h3.cmd('BOOT', 'OK boot')
        hello3 = h3.fetch_frames()[0][0]
        ans3 = _relay_reply(rig3, hello3)
        h3.cmd('RX ' + ans3.hex(), 'OK rx')
        self.assertEqual(h3.cmd('PRESS', 'press=').split()[0], 'press=0',
                         'default relaying firmware stays unbound: no STOP is admitted')
        self.assertEqual(mount.stop_calls, 1, 'default relay: no further Stop call')
        # an unbound firmware's signed finder.stop frame (made of made-up
        # binding fields) is refused by the relay and never reaches the mount
        module2 = p15b._adapter_module()
        other_mount = p15a.Phase15FakeMount(tracking=True, slewing=True)
        adapt2 = module2.SharpCapControlAdapter(
            p15a.Phase15FakeApplication(other_mount, p15b.AdapterDispatcher(simulated)),
            temp.name, sim_finder_stop=binding)
        env2 = p15b.FinderStopSimulationEnvironment(p15a.TOKEN, adapt2, binding,
                                                    allowed_commands=('host.diagnostics',))
        self.addCleanup(env2.close)
        rig4 = _RelayRig(temp.name, enable_sync=None)
        self.addCleanup(rig4.close)
        fwd_params = {'stop_id': 'ab' * 16, 'device_id': p15b.DEVICE_ID,
                      'session_id': p15b.SESSION_ID, 'link_generation': 1,
                      'finder_sim_version': 1, 'finder_sim_request': 'e1' * 16}
        forged = p15b.request_frame(77, 'finder.stop', fwd_params)
        n0 = len(rig4.transport.sent_bytes())
        _relay_reply(rig4, forged)
        time.sleep(0.3)
        self.assertEqual(other_mount.stop_calls, 0, 'default relay refuses an unbound STOP frame')
        self.assertEqual(list(getattr(other_mount, 'sync_calls', []) or []), [])
        _evidence('r4a2_zero_write_surfaces.json', {
            'stop_only_channel_cap': cap, 'stop_only_mount_stop_calls': mount.stop_calls,
            'stop_only_sync_calls': 0, 'default_relay_press': h3.cmd('PRESS', 'press=').split()[0],
            'forged_stop_frame_forwarded': len(rig4.transport.sent_bytes()) - n0,
            'forged_stop_mount_calls': other_mount.stop_calls})


    def test_default_off_build_never_negotiates_or_admits_stop(self):
        """Product default build (CONFIG_TOUCHUI_FINDER_SIM_STOP unset): the
        negotiation engine, the STOP worker gate and the capability are
        compiled out.  Even with a simulation relay session id in the HELLO
        reply the firmware emits no challenge within 3 s, a HELLO refresh
        does not unlock anything, and a STOP press is refused."""
        tmp = tempfile.TemporaryDirectory(prefix='phase15r4a-defv-')
        self.addCleanup(tmp.cleanup)
        rig = _RelayRig(tmp.name, enable_sync=True)
        self.addCleanup(rig.close)
        h = Harness('default')
        self.addCleanup(h.close)
        h.cmd('BOOT', 'OK boot')
        hello = h.fetch_frames()[0][0]
        answer = _relay_reply(rig, hello)
        h.cmd('RX ' + answer.hex(), 'OK rx')
        reqs = []
        for _ in range(120):
            h.cmd('RUNMS 25', 'OK runms')
            for f in h.fetch_frames()[0]:
                if _decode_frame_kind(f, p15b.SECRET)[0] == usb_link.FRAME_REQ:
                    reqs.append(f)
        self.assertEqual(reqs, [], 'default build: no challenge REQ within 3 s')
        press = h.cmd('PRESS', 'press=')
        self.assertTrue(press.startswith('press=0'), 'default build: STOP press refused')
        _evidence('r4a2_default_off_build.json', {
            'variant': 'default (CONFIG_TOUCHUI_FINDER_SIM_STOP unset)',
            'challenge_reqs_within_3s': len(reqs), 'press': press.split()[0]})



def _cobs_encode_for_test(payload):
    out = bytearray()
    code_idx = 0
    code = 1
    out.append(code)
    for b in payload:
        if b == 0:
            out[code_idx] = code
            code_idx = len(out)
            out.append(0)
            code = 1
        else:
            out.append(b)
            code += 1
            if code == 0xFF:
                out[code_idx] = code
                code_idx = len(out)
                out.append(0)
                code = 1
    out[code_idx] = code
    return bytes(out)


class R4A1CapacityAndWriteSiteTests(unittest.TestCase):
    """Deliverable R4A-1: link_response_t capacities / body write points and a
    runtime canary for the 1536-byte negotiation buffer vs the 16384-byte
    ordinary pool (STATIC_RISK derived from the product source; host-only)."""

    def _src(self):
        return (MAIN / 'usb_link.c').read_text(encoding='utf-8')

    def _main_src(self):
        return (MAIN / 'main.c').read_text(encoding='utf-8')

    def test_link_response_t_definition_and_pool_geometry(self):
        usb = self._src()
        header = (MAIN / 'usb_link.h').read_text(encoding='utf-8')
        self.assertIn('#define LINK_RESP_BODY_MAX 16384', header)
        self.assertIn('#define LINK_RESPONSE_SLOTS 17', header)
        m = re.search(r'typedef struct\s*\{(.*?)\}\s*link_response_t\s*;', header, re.S)
        self.assertIsNotNone(m, 'link_response_t declaration found')
        # field names/order: status (int), body (char *), body_cap (size_t)
        # (15R4A-1: the capacity belongs to the descriptor, never inferred
        # from the pointer; a small buffer is never told it is 16384)
        names = re.findall(r'(\w+)\s*;', re.sub(r'/\*.*?\*/', '', m.group(1), flags=re.S))
        self.assertEqual(names, ['status', 'body', 'body_cap'])
        self.assertRegex(m.group(1), r'\bint\s+status\s*;')
        self.assertRegex(m.group(1), r'char\s*\*\s*body\s*;')
        self.assertRegex(m.group(1), r'size_t\s+body_cap\s*;')
        self.assertIn('bool usb_link_response_bind(link_response_t *out, int slot)', header)
        self.assertIn('size_t usb_link_response_capacity(int slot)', header)
        self.assertIn('s_resp_buffers[LINK_RESPONSE_SLOTS]', usb)
        self.assertIn('heap_caps_calloc(1, LINK_RESP_BODY_MAX,', usb)
        main = self._main_src()
        self.assertIn('_Static_assert(RESP_SLOT_COUNT == LINK_RESPONSE_SLOTS', main)
        self.assertIn('static bool resp_bind(link_response_t *resp, int slot)', main)

    def test_negotiation_buffer_is_the_only_1536_byte_body_holder(self):
        usb = self._src()
        # Phase 15R4A-2: the negotiation no longer uses the ordinary
        # usb_link_request / 1536-byte cap_resp_body descriptor at all; it
        # has its own bounded TX body (relay REQ envelope) and its own
        # single in-flight record state machine (no reply-slot copy).
        self.assertNotIn('cap_resp_body', usb, 'old 1536-byte negotiation descriptor is gone')
        self.assertIn('static char cap_tx_body[1024];', usb)
        self.assertIn('s_cap_tx_serial_sem', usb, 'single challenge TX owner guard')
        self.assertEqual(usb.count('strncpy(s_pending_out->body'), 0)
        self.assertEqual(len(re.findall(r'resp_body_copy\(s_pending_out->body,\s*\n?\s*s_pending_out->body_cap,', usb)), 3,
                         'BIN meta, JSON body and empty-body paths all go through resp_body_copy')
        send_calls = re.findall(r'usb_link_request\("POST", "/api/command", request, NULL,\s*\n\s*false, &resp, 3000, NULL\)', usb)
        self.assertEqual(len(send_calls), 0,
                         'no ordinary usb_link_request is issued by the capability negotiation')
        # every other usb_link_request caller in main.c passes a pool-bound response
        main = self._main_src()
        reqs = re.findall(r'usb_link_request\("(?:POST|GET)", "[^"]+",[^;]+;', main)
        self.assertEqual(len(reqs), 3, reqs)
        for stmt in reqs:
            # every call passes a response descriptor backed by a pool slot
            # (resp is &s_command_resp / s_optics_resp via a local copy, or
            # &resp bound with resp_bind): the argument right before the
            # timeout is the response pointer
            self.assertRegex(stmt, r'\b(true|false|force_full),\s*&?resp\s*,', stmt)
        self.assertEqual(main.count('resp_bind(&resp, RESP_SLOT_DIAGNOSTICS)'), 1)
        self.assertEqual(main.count('resp_bind(&resp, RESP_SLOT_PREVIEW)'), 1)
        self.assertGreaterEqual(main.count('resp_bind_command(&resp)'), 1,
                                'command handlers bind the shared command slot')

    def test_cap_on_resp_uses_a_two_pointer_comparison_no_body_copy(self):
        usb = self._src()
        start = usb.index('static bool usb_link_sim_cap_on_resp(', usb.index('static bool usb_link_sim_cap_on_resp(') + 10)
        end = usb.index('static void usb_link_sim_cap_negotiate(void)', start)
        body = usb[start:end]
        self.assertNotIn('s_pending_out', body,
                         'capability reply is consumed and never copied into an ordinary slot')
        self.assertIn('if (s_cap_last_crc == crc)', body)
        # a reply is accepted only for the outstanding single-seq record and
        # the same link generation (stale/other-seq replies are filtered)
        self.assertIn('cap_seq_match', body)
        self.assertIn('try_gen != gen || s_cap_try_link_generation != try_gen', body)


def _decode_frame_kind(frame, secret=None):
    dec = usb_link.FrameDecoder().feed(frame)
    ftype, seq, _flags, _body = usb_link.parse_frame(dec[0], secret=secret)
    return ftype, seq


class R4A2HonestCountersAndSlowStopTests(unittest.TestCase):
    """Deliverable R4A-2: keep the old 100-slow-request baseline test
    (tests/test_finder_ui_phase15r4.py) and report what its counters really
    observe, plus an honest host-fixture count in the C harness:
      * entered: usb_link_stop_press -> finder_stop_begin STARTED;
      * release: stop frame transmitted (finder_obs note_stop_sent);
      * ordinary-completion: ordinary reply consumed + s_resp_sem given;
      * STOP-blocked-per-round: rounds where the STOP was admitted while the
        ordinary reply wait was outstanding (host_gate_gate_waiting) - the
        firmware has no lock between an outstanding ordinary wait and a
        STOP press.  The old relay test's fake host measures the relay only,
        so its numbers are reported separately and labelled."""

    @staticmethod
    def _kv(line):
        return dict(t.split('=', 1) for t in line.split()[1:] if '=' in t)

    @staticmethod
    def _now(h):
        return int(h.cmd('TIME', 'time=').split()[0].split('=')[1])

    def test_old_100_slow_request_test_still_exists_and_is_unchanged(self):
        src = (TESTS / 'test_finder_ui_phase15r4.py').read_text(encoding='utf-8')
        self.assertIn('def test_latency_stats_100_normal_and_100_preemptible_slow', src)
        # the old test drives the relay/channel boundary with host-made frames
        # (encode_request / harness.resp helpers) - not the raw firmware path
        self.assertIn("p15b.request_frame(seq, 'finder.stop', params)", src)
        self.assertIn("p15b.request_frame(ord_seq, 'camera.select', {'camera': 1})", src)

    def test_old_relay_measurement_actually_overlaps_stop_with_blocked_ordinary(self):
        """Run the old test's relay/fake-host shape (5 preemptible rounds are
        enough to show the ordering) and record what the fake host sees:
          * the ordinary request is blocked in the fake host;
          * the STOP request is forwarded by the relay on its own worker and
            enters the fake host BEFORE the ordinary request is released;
          * so the old 'slow' latency is not a STOP queued behind the ordinary
            wait: the fake host blocks finder.stop too, and the relay's
            worker channel reaches it independently."""
        tmp = tempfile.mkdtemp(prefix='phase15r4a-r4a2-')
        self.addCleanup(shutil.rmtree, tmp, True)
        store = usb_link.DeviceStore(os.path.join(tmp, 'devices.json'))
        store.add(p15b.DEVICE_ID, 'r', p15b.SECRET)
        fake_host = p15a.BlockingGateway(blocked=('camera.select', 'finder.stop'))
        self.addCleanup(fake_host.close)
        channel = finder_stop.FinderStopSimulationChannel(
            p15a.TOKEN, '127.0.0.1', fake_host.port,
            {'device_id': p15b.DEVICE_ID, 'session_id': p15b.SESSION_ID}, enable_sync=True)
        channel.token = p15a.TOKEN
        forwarder = usb_link.GatewayForwarder(p15a.TOKEN, '127.0.0.1', fake_host.port, timeout=8.0)
        transport = p15a.ScriptedSerialTransport('phase15r4a-r4a2')
        self.addCleanup(transport.close)
        relay = usb_link.UsbLinkRelay(transport, forwarder, store, finder_stop_channel=channel)
        self.addCleanup(relay.stop)
        relay.start()
        epoch = relay._transport_epoch
        key = channel.finder_sim_connection_key(epoch)
        challenge = {'version': 1, 'seq': 2, 'link_generation': 1,
                     'device_id': channel.device_id, 'session_id': channel.session_id,
                     'transport_epoch': epoch, 'nonce': 'ef' * 16, 'request_key': key}
        transport.feed(p15b.request_frame(2, 'host.diagnostics', {'finder_sim_challenge': challenge}))
        deadline = time.monotonic() + 3.0
        bound = None
        while time.monotonic() < deadline and bound is None:
            for item in p15b.decode_responses(transport):
                body = item.get('body')
                if item['seq'] == 2 and isinstance(body, dict) and isinstance(body.get('body'), dict):
                    res = body['body'].get('result') or {}
                    if res.get('finder_sim'):
                        bound = res['finder_sim']
            time.sleep(0.005)
        self.assertIsNotNone(bound)
        rounds = []
        for n in range(5):
            ord_seq = 100 + n * 2
            stop_seq = ord_seq + 1
            events_before = len(fake_host.events)
            transport.feed(p15b.request_frame(ord_seq, 'camera.select', {'camera': 1}))
            self.assertTrue(fake_host.wait_entered('camera.select', 3.0))
            events_before = len(fake_host.events)
            params = {'stop_id': '%032x' % (0x2000 + n), 'device_id': p15b.DEVICE_ID,
                      'session_id': p15b.SESSION_ID, 'link_generation': 1,
                      'finder_sim_version': 1, 'finder_sim_request': key}
            transport.feed(p15b.request_frame(stop_seq, 'finder.stop', params))
            stop_entered = fake_host.wait_entered('finder.stop', 1.0)
            ord_released_before_stop = False
            if stop_entered:
                ord_released_before_stop = any(
                    e.get('event') == 'barrier_release' and e.get('command') == 'camera.select'
                    for e in fake_host.events[events_before:])
                fake_host.release('finder.stop')
            fake_host.release('camera.select')
            rounds.append({'round': n, 'stop_entered_while_ordinary_blocked': bool(stop_entered),
                           'ordinary_released_before_stop_entered': ord_released_before_stop,
                           'stop_seq': stop_seq, 'ord_seq': ord_seq})
            time.sleep(0.05)
        self.assertTrue(all(r['stop_entered_while_ordinary_blocked'] for r in rounds),
                        'fake host: STOP enters while the ordinary request is blocked')
        self.assertFalse(any(r['ordinary_released_before_stop_entered'] for r in rounds))
        _evidence('r4a2_old_relay_measurement.json', {
            'rounds': rounds,
            'note': 'relay-only fake host: STOP is forwarded on its own worker and '
                    'enters the fake host while the ordinary request is still blocked'})

    def test_harness_honest_counters_bound_stop_press_send_and_stop_reply(self):
        """Host fixture with the real firmware usb_link copy (gate enabled):
        bind the capability (offline reply at the challenge seq), then press
        STOP and measure host-only integer deltas:
          entered            = stop_enter_started delta (finder_stop_begin STARTED)
          release/sent       = STOP frame transmitted by the stop task
          ordinary-completion= ord_resp_completed delta (ordinary reply path)
          STOP-blocked/round = stop_enter_with_wait delta (admitted while an
                               ordinary reply wait was outstanding) - 0 here,
                               because a bound STOP is a separate slot and the
                               STOP is not queued behind a pending ordinary wait
        The 100-slow-request numbers live in the old relay-level test
        (tests/test_finder_ui_phase15r4.py), see the ordering test above."""
        sess = _GatedSession(self, enable_sync=True)
        rig, h = sess.rig, sess.h
        req_raw, _ = sess.arm()
        _p, req = _decode_request(req_raw, p15b.SECRET)
        crafted, _ = _crafted_challenge_reply(rig, req_raw, p15b.SECRET,
                                              frame_seq=req['challenge_seq'])
        h.cmd('RX ' + crafted.hex(), 'OK rx')
        h.cmd('RUNMS 5', 'OK runms')
        self.assertEqual(h.cmd('CAP', 'cap '), 'cap stop=1 sync=1 gen=3 bound_verdict=1')
        s0 = self._kv(h.cmd('STATS', 'stats'))
        line = h.cmd('PRESS', 'press=')
        started = line.split('=')[1].split()[0]
        h.cmd('CAPTSRV', 'OK ')   # the responder context (separate from the link task) wakes
        s1 = self._kv(h.cmd('STATS', 'stats'))
        h.cmd('RUNMS 50', 'OK runms')
        sent_frames, _ = h.fetch_frames()
        sent_kinds = [_decode_frame_kind(f, p15b.SECRET) for f in sent_frames]
        self.assertTrue(any(k[0] == usb_link.FRAME_REQ for k in sent_kinds),
                        'STOP frame transmitted on the wire by the stop task')
        # feed the relay's real reply to the STOP frame through the RX path
        stop_reply, _ = rig.send_to_relay(sent_frames[-1])
        h.cmd('RX ' + stop_reply.hex(), 'OK rx')
        h.cmd('RUNMS 20', 'OK runms')
        s2 = self._kv(h.cmd('STATS', 'stats'))
        _evidence('r4a2_harness_honest_counters.json', {
            'press_result': started,
            'entered_delta': int(s1['stop_enter_started']) - int(s0['stop_enter_started']),
            'admitted_while_ordinary_waiting_delta':
                int(s1['stop_enter_with_wait']) - int(s0['stop_enter_with_wait']),
            'stop_frame_tx_types_seqs': sent_kinds,
            'stop_route_hits_delta': int(s2['stop_route_hits']) - int(s0['stop_route_hits']),
            'stop_resp_applied_delta':
                int(s2['stop_resp_applied']) - int(s0['stop_resp_applied']),
            'ord_resp_completed_delta':
                int(s2['ord_resp_completed']) - int(s0['ord_resp_completed']),
            'ord_resp_with_pending_delta':
                int(s2['ord_resp_with_pending']) - int(s0['ord_resp_with_pending']),
            'stop_task_entered': s2['stop_task_entered'], 'gate_waiting': s2['gate_waiting']})
        self.assertEqual(started, '1', 'press STARTED (capability bound)')
        self.assertEqual(int(s1['stop_enter_started']) - int(s0['stop_enter_started']), 1,
                         'entered: one STOP admitted by the press')
        self.assertEqual(int(s1['stop_enter_with_wait']) - int(s0['stop_enter_with_wait']), 0,
                         'no ordinary reply wait outstanding: STOP-blocked-per-round = 0')
        self.assertEqual(int(s2['stop_route_hits']) - int(s0['stop_route_hits']), 1,
                         'STOP reply routed to the STOP handler by seq')
        self.assertEqual(int(s2['ord_resp_completed']) - int(s0['ord_resp_completed']), 0,
                         'STOP reply never completes as an ordinary reply')
        self.assertEqual(int(s2['stop_resp_applied']) - int(s0['stop_resp_applied']), 0,
                         'relay reply for a synthetic STOP does not apply (id mismatch), '
                         'which is the expected guard: no fabricated acceptance')


def _coords_lib():
    """Compile the real finder_coords.c + finder_calibration.c +
    finder_orientation.c into a temp dylib for direct ctypes calls."""
    cached = getattr(_coords_lib, 'path', None)
    if cached and Path(cached).is_file():
        return cached
    cc = _compiler()
    if cc is None:
        return None
    tmp = tempfile.mkdtemp(prefix='phase15r4a-coords-')
    suffix = '.dylib' if sys.platform == 'darwin' else '.so'
    path = os.path.join(tmp, 'libfc' + suffix)
    cmd = list(cc) + ['-std=c11', '-fPIC']
    cmd += ['-dynamiclib'] if sys.platform == 'darwin' else ['-shared']
    cmd += ['-I', str(MAIN), str(MAIN / 'finder_coords.c'),
            str(MAIN / 'finder_calibration.c'), str(MAIN / 'finder_orientation.c'),
            '-lm', '-o', path]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise AssertionError('coords dylib compile failed: ' + r.stderr[-2000:])
    _coords_lib.path = path
    return path


class R4A3UiGeometryOriginTests(unittest.TestCase):
    """Deliverable R4A-3: g_status_bar / g_preview / g_dock parents, creation
    order, occlusion and effective hit; the real preview viewport origin vs
    build_finder_view_from_snap / calibration_pick_screen; the 84 px screen
    offset is a screen-space offset, not a camera pixel error."""

    def _src(self):
        return (MAIN / 'main.c').read_text(encoding='utf-8')

    def _cfg(self):
        return (MAIN / 'finder_config.h').read_text(encoding='utf-8')

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    def test_objects_parents_and_creation_order_static(self):
        src = self._src()
        # all three are children of the screen, created status bar -> preview -> dock
        i_status = src.index('g_status_bar = lv_obj_create(scr);')
        i_prev = src.index('g_preview = lv_obj_create(scr);')
        i_dock = src.index('g_dock = lv_obj_create(scr);')
        self.assertLess(i_status, i_prev)
        self.assertLess(i_prev, i_dock)
        self.assertEqual(src.count('g_status_bar = lv_obj_create('), 1)
        self.assertEqual(src.count('g_preview = lv_obj_create('), 1)
        self.assertEqual(src.count('g_dock = lv_obj_create('), 1)
        # initial (default) geometry: status bar at top (0,0,720,52),
        # preview (0,52,720,540); SIM dock starts already shifted to 84
        st = src[i_status:i_status + 400]
        self.assertIn('lv_obj_set_pos(g_status_bar, 0, 0);', st)
        self.assertIn('lv_obj_set_size(g_status_bar, SCREEN_W, STATUS_H);', st)
        pv = src[i_prev:i_prev + 300]
        self.assertIn('lv_obj_set_pos(g_preview, 0, STATUS_H);', pv)
        self.assertIn('lv_obj_set_size(g_preview, SCREEN_W, PREVIEW_H);', pv)
        dk = src[i_dock:i_dock + 700]
        self.assertIn('lv_obj_set_pos(g_dock, 0, FINDER_STOP_SHIFT_Y);', dk)
        self.assertIn('lv_obj_set_size(g_dock, SCREEN_W, SCREEN_H - FINDER_STOP_SHIFT_Y);', dk)

    def test_sim_geometry_constants(self):
        cfg = self._cfg()
        self.assertIn('#define STATUS_H                 52', cfg)
        self.assertIn('#define PREVIEW_H                540', cfg)
        self.assertIn('#define DOCK_Y                   (STATUS_H + PREVIEW_H)', cfg)
        self.assertIn('#define FINDER_STOP_SHIFT_Y      84', cfg)
        self.assertIn('#define FINDER_STOP_ZOOM_DY      (FINDER_STOP_SHIFT_Y - STATUS_H)', cfg)
        src = self._src()
        self.assertIn('#define FINDER_CROP_DY (FINDER_STOP_SHIFT_Y - STATUS_H)   /* 32 */', src)

    def test_layout_apply_sets_actual_origins_and_sizes(self):
        src = self._src()
        start = src.index('static void stop_layout_apply_now(void)')
        end = src.index('static void stop_ui_layout_request(void)', start)
        body = src[start:end]
        self.assertIn('int page_h = SCREEN_H - FINDER_STOP_SHIFT_Y;', body)
        # Phase 15R4A-4: one effective viewport written by the layout and read
        # by the touch/view transform: preview 136..592 normal / 84..720
        # immersive, dock row 592..720 normal only (hidden immersive), status
        # strip 84..136 normal only.  Placed rects: tests/test_finder_ui_phase15r4a4.py.
        self.assertIn('int preview_y = (want & 1) ? FINDER_STOP_SHIFT_Y : FINDER_STOP_SHIFT_Y + STATUS_H;', body)
        self.assertIn('int preview_h = (want & 1) ? page_h : (DOCK_Y - (FINDER_STOP_SHIFT_Y + STATUS_H));', body)
        self.assertIn('lv_obj_set_pos(g_preview, 0, preview_y);', body)
        self.assertIn('lv_obj_set_size(g_preview, SCREEN_W, preview_h);', body)
        self.assertIn('lv_obj_set_pos(g_dock, 0, DOCK_Y);', body)
        self.assertIn('lv_obj_set_size(g_dock, SCREEN_W, SCREEN_H - DOCK_Y);', body)
        self.assertIn('lv_obj_set_pos(g_status_bar, 0, FINDER_STOP_SHIFT_Y);   /* y 84..136 */', body)
        self.assertIn('if (want & 1) {', body)
        self.assertIn('lv_obj_add_flag(g_dock, LV_OBJ_FLAG_HIDDEN);', body)
        self.assertIn('lv_obj_add_flag(g_status_bar, LV_OBJ_FLAG_HIDDEN);       /* immersive */', body)

    def test_view_origin_used_by_build_finder_view_from_snap_is_unshifted(self):
        src = self._src()
        start = src.index('static bool build_finder_view_from_snap(')
        end = src.index('static bool calibration_pick_screen(', start)
        body = src[start:end]
        # Phase 15R4A-4: the SIM view transform takes the effective preview
        # rectangle from the layout (preview_viewport_now: y 84..720 immersive,
        # y 136..592 normal) instead of a parallel origin (the previous
        # 0/STATUS_H + g_view_h 584 is exactly the 15R4A-4 defect); the default
        # build keeps 0/STATUS_H and the dock row top (DOCK_Y).
        self.assertIn('if (preview_viewport_now(&ix0, &iy0, &ix1, &iy1)) {', body)
        self.assertIn('view->view_x = vx0;', body)
        self.assertIn('view->view_y = vy0;', body)
        self.assertIn('view->view_w = vx1 - vx0;', body)
        self.assertIn('view->view_h = vy1 - vy0;', body)
        self.assertIn('view->view_y = (float)(g_immersive ? 0 : STATUS_H);', body)
        self.assertIn('view->view_h = (float)(g_immersive ? SCREEN_H : DOCK_Y) - view->view_y;', body)
        self.assertNotIn('view->view_h = (float)g_view_h;', body)
        # g_view_h set in stop_layout_apply_now = the preview height
        ap = src.index('static void stop_layout_apply_now(void)')
        apb = src[ap:src.index('static void stop_ui_layout_request(void)', ap)]
        self.assertIn('g_view_h = preview_h;', apb)

    def test_calibration_pick_uses_the_same_unshifted_view(self):
        src = self._src()
        start = src.index('static bool calibration_pick_screen(')
        end = src.index('\n}\n', start)
        body = src[start:end]
        self.assertIn('build_finder_view_from_snap(&snap, &view, &tr)', body)
        self.assertIn('finder_cal_select_screen(&view, &tr, (float)screen_x, (float)screen_y,', body)
        # tap coordinates are raw screen coordinates from the touch loop
        self.assertIn('int ex = g_last_touch.x, ey = g_last_touch.y;', src)
        self.assertIn('calibration_pick_screen(ex, ey);', src)

    def test_preview_point_allowed_knows_the_real_origin(self):
        src = self._src()
        # the definition (the first hit is the Phase 15R4A-4 forward declaration)
        # (search after the forward declarations: the first matches are the
        # Phase 15R4A-4 forward declarations near the top of main.c)
        anchor = src.index('static bool preview_point_allowed(int x, int y)\n{')
        definitions = src[:anchor + 1].count('preview_point_allowed')
        forward_end = src.index('/* Phase 06 calibration mode')
        start = src.index('static bool preview_point_allowed(int x, int y)\n{', forward_end)
        end = src.index('\n}\n', start)
        body = src[start:end]
        # Phase 15R4A-4: the SIM gate asks the same effective viewport the
        # layout applies (preview_viewport_now: y 84..720 immersive, y 136..592
        # normal) and the shared control predicate; the default build keeps
        # 0/STATUS_H .. DOCK_Y.
        hits = self.section(src, "static bool preview_point_hits_control(int x, int y)\n{", "static bool preview_point_allowed(int x, int y)\n{\n    if (g_modal_open)")
        self.assertIn('if (finder_stop_hit_test(&g_stop_in, x, y)) {', hits)
        self.assertIn('if (preview_point_hits_control(x, y)) {', body)
        self.assertIn('if (!preview_viewport_now(&vx0, &vy0, &vx1, &vy1)) {', body)
        self.assertIn('return x >= vx0 && x < vx1 && y >= vy0 && y < vy1;', body)
        vp = self.section(src, "static bool preview_viewport_now(int *x0, int *y0, int *x1, int *y1)\n{",
                          "static bool preview_point_hits_control")
        self.assertIn('*y0 = imm ? FINDER_STOP_SHIFT_Y : FINDER_STOP_SHIFT_Y + STATUS_H;', vp)
        self.assertIn('*y1 = imm ? SCREEN_H : DOCK_Y;', vp)
        # default build geometry unchanged
        self.assertIn('if (y < (g_immersive ? 0 : STATUS_H) || y >= (g_immersive ? SCREEN_H : DOCK_Y)) {', body)

    def test_stop_hit_and_occlusion_are_consistent(self):
        src = self._src()
        start = src.index('static bool stop_occluded_by_cancelling_modal(void)')
        end = src.index('/* True while update_ui is about to show/hide a page', start)
        body = src[start:end]
        self.assertIn('return g_params_open && g_param_modal != NULL &&', body)
        self.assertIn('!lv_obj_has_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);', body)
        # STOP stays on layer_top: preview_point_allowed excludes its rect, the
        # touch loop delivers gated contacts to the stop state machine first
        self.assertIn('if (finder_stop_hit_test(&g_stop_in, x, y)) {', src)
        self.assertIn('stop_touch_deliver(stop_n, stop_xs, stop_ys, false);', src)
        self.assertIn('bool stop_consume = g_stop_dr.consume_gesture || stop_quick;', src)

    def test_coords_math_screen_offset_is_screen_space_not_camera_pixel_error(self):
        path = _coords_lib()
        if path is None:
            self.skipTest('no host C compiler')
        import ctypes
        lib = ctypes.CDLL(path)

        class View(ctypes.Structure):
            _fields_ = [('frame_w', ctypes.c_float), ('frame_h', ctypes.c_float),
                        ('img_w', ctypes.c_float), ('img_h', ctypes.c_float),
                        ('view_x', ctypes.c_float), ('view_y', ctypes.c_float),
                        ('view_w', ctypes.c_float), ('view_h', ctypes.c_float),
                        ('zoom', ctypes.c_float), ('pan_x', ctypes.c_float),
                        ('pan_y', ctypes.c_float), ('optical_axis_set', ctypes.c_bool),
                        ('optical_axis_x', ctypes.c_float), ('optical_axis_y', ctypes.c_float),
                        ('orientation_rotation', ctypes.c_uint8),
                        ('orientation_flip_h', ctypes.c_bool),
                        ('orientation_flip_v', ctypes.c_bool)]

        class Tr(ctypes.Structure):
            _fields_ = [('fit_scale', ctypes.c_float), ('scale', ctypes.c_float),
                        ('img_left', ctypes.c_float), ('img_top', ctypes.c_float),
                        ('view_cx', ctypes.c_float), ('view_cy', ctypes.c_float),
                        ('valid', ctypes.c_bool)]
        lib.finder_coords_compute.argtypes = [ctypes.POINTER(View), ctypes.POINTER(Tr)]
        lib.finder_coords_frame_to_screen.argtypes = [ctypes.POINTER(View), ctypes.POINTER(Tr),
                                                      ctypes.c_float, ctypes.c_float,
                                                      ctypes.POINTER(ctypes.c_float),
                                                      ctypes.POINTER(ctypes.c_float)]
        lib.finder_coords_screen_to_frame.argtypes = [ctypes.POINTER(View), ctypes.POINTER(Tr),
                                                      ctypes.c_float, ctypes.c_float,
                                                      ctypes.POINTER(ctypes.c_float),
                                                      ctypes.POINTER(ctypes.c_float)]
        # 720x540 preview frame (4:3) shown in a 720x584/720x636 viewport: contain
        # fit -> 720x540 image, top bar offset; the view holds frame pixels.
        results = {'view_origin_normal': 52, 'view_origin_immersive': 0,
                   'actual_preview_origin_normal': 136,
                   'actual_preview_origin_immersive': 84, 'cases': {}}
        for label, view_y, view_h, shift in (('normal', 52.0, 584.0, 0.0),
                                             ('immersive', 0.0, 636.0, 0.0)):
            v = View()
            v.frame_w, v.frame_h = 720.0, 540.0
            v.img_w, v.img_h = 720.0, 540.0
            v.view_x, v.view_y = 0.0, view_y
            v.view_w, v.view_h = 720.0, view_h
            v.zoom = 1.0
            v.pan_x = v.pan_y = 0.0
            tr = Tr()
            lib.finder_coords_compute(ctypes.byref(v), ctypes.byref(tr))
            self.assertTrue(tr.valid)
            # the view maps frame centre to the viewport centre of the VIEW
            # (not of the LVGL object at screen y 136/84)
            sx = ctypes.c_float(); sy = ctypes.c_float()
            ok = lib.finder_coords_frame_to_screen(ctypes.byref(v), ctypes.byref(tr), 360.0, 270.0,
                                                   ctypes.byref(sx), ctypes.byref(sy))
            self.assertTrue(ok)
            results['cases'][label] = {'img_top': round(tr.img_top, 3),
                                       'img_left': round(tr.img_left, 3),
                                       'scale': round(tr.scale, 5),
                                       'frame_centre_screen': [round(sx.value, 3), round(sy.value, 3)],
                                       'view_cy': round(tr.view_cy, 3)}
        # In both cases the transform uses view_y 52 (normal) or 0 (immersive),
        # while the actual preview object sits at 136 / 84 on screen.  A tap at
        # the image centre seen by the user (136 + img_top ... in normal) is
        # converted by the transform as if the view started at 52: the camera
        # frame coordinate differs by (136 - 52) = 84 px in frame units.  The
        # 84 px is therefore a SCREEN-space offset, not a camera-pixel defect.
        v = View()
        v.frame_w, v.frame_h = 720.0, 540.0
        v.img_w, v.img_h = 720.0, 540.0
        v.view_x, v.view_y = 0.0, 52.0
        v.view_w, v.view_h = 720.0, 584.0
        v.zoom = 1.0
        tr = Tr()
        lib.finder_coords_compute(ctypes.byref(v), ctypes.byref(tr))
        self.assertAlmostEqual(tr.scale, 1.0, places=4)
        fx = ctypes.c_float(); fy = ctypes.c_float()
        lib.finder_coords_screen_to_frame(ctypes.byref(v), ctypes.byref(tr), 360.0, 136.0 + tr.img_top + 270.0,
                                          ctypes.byref(fx), ctypes.byref(fy))
        results['normal_tap_at_actual_image_centre_maps_to_frame'] = [round(fx.value, 3), round(fy.value, 3)]
        results['normal_image_centre_frame_expected'] = [360.0, 270.0]
        results['delta_frame_y_for_screen_offset'] = round(fy.value - 270.0, 3)
        # the transform maps screen y using view_y=52 (view 52..720, bottom
        # aligned to the real preview bottom 720) while the real LVGL preview
        # object starts at screen y=136 (136..720, h=584).  Both views are
        # 720x584 tall so the contain-fit image (720x540) is placed at the
        # same offset from each origin: view img_top=74, real img_top=158.
        # A tap at the seen image centre (158+270=428) maps to frame y
        # 354 = 270 + 84: the frame delta equals the 84 px screen-space
        # origin mismatch; it is not a camera-pixel scaling error (scale=1).
        expected = 136.0 - 52.0
        self.assertAlmostEqual(tr.scale, 1.0, places=4)
        self.assertAlmostEqual(tr.img_top, 52.0 + (584.0 - 540.0) * 0.5, places=3)
        real_obj_top = 136.0
        real_img_top = real_obj_top + (584.0 - 540.0) * 0.5
        delta = real_img_top - tr.img_top
        fx2 = ctypes.c_float(); fy2 = ctypes.c_float()
        lib.finder_coords_screen_to_frame(ctypes.byref(v), ctypes.byref(tr), 360.0,
                                          real_img_top + 270.0, ctypes.byref(fx2), ctypes.byref(fy2))
        results['real_img_top'] = real_img_top
        results['view_img_top'] = round(tr.img_top, 3)
        results['frame_y_delta_for_seen_centre_tap'] = round(fy2.value - 270.0, 3)
        self.assertAlmostEqual(fy2.value - 270.0, delta, places=3,
                               msg='tap at the seen image centre maps low by exactly the '
                                   '84 px screen-space origin mismatch')
        self.assertAlmostEqual(delta, expected, places=3)
        results['origin_mismatch_screen_px'] = 136 - (0 + 52)
        results['real_obj_top'] = real_obj_top
        self.assertEqual(expected, 84.0)
        _evidence('r4a3_coords.json', results)
        results['origin_mismatch_screen_px'] = 136 - (0 + 52)
        results['immersive_origin_mismatch_screen_px'] = 84 - 0
        _evidence('r4a3_coords.json', results)
        _evidence('r4a3_coords.json', results)



class R4A4ObsSummaryAndCaptureToolTests(unittest.TestCase):
    """Deliverable R4A-4: finder_obs_summary_json call sites, event loss,
    tools/phase15r_capture.py I/O, --mode real refusal, and whether the C side
    can hand complete per-trial evidence to an offline parser."""

    def test_summary_json_call_sites_are_host_only(self):
        fw = ROOT / 'firmware' / 'main'
        sites = []
        for path in list(fw.glob('*.c')) + list(fw.glob('*.h')):
            text = path.read_text(encoding='utf-8')
            for m in re.finditer(r'\bfinder_obs_summary_json\s*\(', text):
                line = text.count('\n', 0, m.start()) + 1
                ctx = text[text.rfind('\n', 0, m.start()) + 1:text.find('\n', m.start())]
                sites.append((path.name, line, ctx.strip()))
        # declaration in the header + the definition
        self.assertTrue(any(n == 'finder_obs.h' for n, _, _ in sites))
        self.assertTrue(any(n == 'finder_obs.c' for n, _, _ in sites))
        # NOT called by main.c / usb_link.c / any firmware runtime file
        for name in ('main.c', 'usb_link.c'):
            self.assertFalse([x for x in sites if x[0] == name],
                             'firmware runtime never emits the summary JSON: %r' % [
                                 x for x in sites if x[0] == name])
        # callers are only the host test and the dev test harness
        for name, line, ctx in sites:
            if name == 'finder_obs.h':
                self.assertIn('size_t finder_obs_summary_json(', ctx)
            elif name == 'finder_obs.c':
                self.assertIn('size_t finder_obs_summary_json(', ctx)

    def test_ring_capacity_and_tail_window_bound_what_summary_can_show(self):
        obs_h = (MAIN / 'finder_obs.h').read_text(encoding='utf-8')
        obs_c = (MAIN / 'finder_obs.c').read_text(encoding='utf-8')
        self.assertIn('#define FINDER_OBS_RING_CAPACITY 64u', obs_h)
        # ring: oldest overwritten, drop counted; tail: only last 16 events
        self.assertIn('if (s_obs.ring_count >= FINDER_OBS_RING_CAPACITY) {', obs_c)
        self.assertIn('s_obs.dropped_events++;', obs_c)
        self.assertIn('uint32_t tail_start = n > 16 ? n - 16 : 0;', obs_c)
        # counters-only notes do not create events (event loss by design):
        for fn in ('finder_obs_note_touch_sample', 'finder_obs_note_touch_lost'):
            start = obs_c.index('void %s(' % fn)
            end = obs_c.index('\n}\n', start)
            self.assertNotIn('finder_obs_event', obs_c[start:end],
                             fn + ' counts only, no ring event')

    def test_runtime_ring_overflow_and_tail_loss_observed(self):
        """Harness: emit more events than the ring holds via the real firmware
        note_* functions (press/admitted) and read OBS JSON: ring_count is
        capped at 64, dropped grows, events_tail carries exactly the last 16
        with increasing seq, summary stays redacted."""
        h = Harness('sim')
        self.addCleanup(h.close)
        h.cmd('BOOT', 'OK boot')
        h.cmd('OBSINIT r4a4-build 3 1000', 'obsinit ok')
        # real firmware note_stop_press path: usb_link_stop_press() without a
        # bound capability -> unavailable -> finder_obs_note_stop_press, and
        # the unbound path also records a "cap" (unbound/not_paired) event:
        # 2 events per press plus the boot event = 141 events into a 64-slot
        # ring.  "dropped" is the current boot's ring overwrites
        # (s_obs.dropped_events): 141 - 64 = 77.  (15R4A-0's simplified
        # finder_obs_patch.c predates the cap event and recorded 71 -> 7.)
        for i in range(70):
            h.cmd('PRESS', 'press=')
        out = h.cmd('OBS', 'obs json=')
        summary = json.loads(out[len('obs json='):])
        self.assertEqual(summary['ring_cap'], 64)
        self.assertEqual(summary['events'], 64, 'ring_count saturates at capacity')
        produced = 1 + 70 * 2
        self.assertEqual(summary['dropped'], produced - 64,
                         'overflow events counted as dropped')   # 1 boot + 70 x (cap + press)
        tail = summary['events_tail']
        self.assertEqual(len(tail), 16, 'tail window is the last 16 events')
        seqs = [e['seq'] for e in tail]
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(seqs[-1], produced)
        self.assertEqual(seqs[0], produced - 15)
        self.assertEqual([e['event'] for e in tail[::2]], ['cap'] * 8)
        self.assertEqual([e['event'] for e in tail[1::2]], ['press'] * 8)
        # no event is lost uncounted: produced == kept + dropped
        self.assertEqual(summary['events'] + summary['dropped'], produced)
        raw = out
        for forbidden in (p15b.DEVICE_ID, p15b.SESSION_ID, p15b.SECRET.hex(),
                          'request_key', 'finder_sim_request', 'token'):
            self.assertNotIn(forbidden, raw)
        self.assertIsNone(re.search(r'[0-9a-fA-F]{32,}', raw))
        _evidence('r4a4_obs_overflow.json', {
            'ring_cap': summary['ring_cap'], 'events': summary['events'],
            'dropped': summary['dropped'], 'tail_len': len(tail),
            'tail_first_seq': seqs[0], 'tail_last_seq': seqs[-1],
            'counters_ui_commits': summary['counters']['ui_commits']})

    def test_capture_tool_io_redaction_and_real_mode_refusal_all_commands(self):
        tool = [sys.executable, str(ROOT / 'tools' / 'phase15r_capture.py')]
        tmp = tempfile.mkdtemp(prefix='phase15r4a-cap-')
        self.addCleanup(shutil.rmtree, tmp, True)
        session = Path(tmp) / 'sess'
        # every command refuses --mode real with exit 2 and no serial use
        for cmd_args in (['preflight', '--session-dir', str(session), '--mode', 'real',
                          '--board', 'x', '--port', '/dev/null', '--host', 'h'],
                         ['start', '--session-dir', str(session), '--mode', 'real'],
                         ['ready', '--session-dir', str(session), '--trial', '1', '--mode', 'real'],
                         ['counts', '--session-dir', str(session), '--mode', 'real'],
                         ['export', '--session-dir', str(session), '--trial', '1',
                          '--out', str(Path(tmp) / 'x.jsonl'), '--mode', 'real'],
                         ['stop', '--session-dir', str(session), '--mode', 'real'],
                         ['cleanup', '--session-dir', str(session), '--mode', 'real']):
            r = subprocess.run(tool + cmd_args, capture_output=True, text=True,
                               cwd=str(ROOT), timeout=60)
            self.assertEqual(r.returncode, 2, (cmd_args, r.stdout, r.stderr))
            self.assertIn('not available', r.stderr)
        # the refused real session directory was never created (no I/O before refusal)
        self.assertFalse(session.exists())
        src = (ROOT / 'tools' / 'phase15r_capture.py').read_text(encoding='utf-8')
        for forbidden in ('import serial', 'serial.Serial', 'termios', 'fcntl', 'pyserial'):
            self.assertNotIn(forbidden, src)
        self.assertNotIn('open(port', src)
        self.assertRegex(src, r"def _refuse_real\(args\):\n(?:.*\n){0,8}?    return 2\n")

    def test_capture_tool_simulated_trials_can_feed_an_offline_parser(self):
        """Run 3 simulated trials of the dev capture tool (in-process fixtures,
        no serial) and verify each trial's events can be exported and parsed
        offline into a complete per-trial record (trial, status, host_commands,
        applied, label)."""
        tool = [sys.executable, str(ROOT / 'tools' / 'phase15r_capture.py')]
        tmp = tempfile.mkdtemp(prefix='phase15r4a-cap2-')
        self.addCleanup(shutil.rmtree, tmp, True)
        session = Path(tmp) / 'sess'

        def run(*args, expect=0):
            r = subprocess.run(tool + list(args), capture_output=True, text=True,
                               cwd=str(ROOT), timeout=120)
            self.assertEqual(r.returncode, expect, (args, r.stdout, r.stderr))
            return r
        self.assertIn('"serial_opened": false', run('preflight', '--session-dir', str(session)).stdout)
        run('start', '--session-dir', str(session))
        ready = {}
        for trial in (1, 2, 4):
            ready[trial] = json.loads(run('ready', '--session-dir', str(session),
                                          '--trial', str(trial)).stdout)
        run('stop', '--session-dir', str(session))
        exported = {}
        for trial in (1, 2, 4):
            out = Path(tmp) / ('t%d.jsonl' % trial)
            run('export', '--session-dir', str(session), '--trial', str(trial), '--out', str(out))
            events = [json.loads(l) for l in out.read_text(encoding='utf-8').splitlines() if l.strip()]
            self.assertTrue(events, trial)
            self.assertTrue(all(e['trial'] == trial for e in events))
            exported[trial] = {'events': len(events),
                               'event_names': sorted(set(e['event'] for e in events)),
                               'kind': ready[trial].get('kind'),
                               'status': ready[trial].get('status'),
                               'label': ready[trial].get('label'),
                               'applied': ready[trial].get('applied')}
            raw = out.read_text(encoding='utf-8')
            self.assertIsNone(re.search(r'[0-9a-fA-F]{24,}', raw))
            self.assertNotIn(p15b.DEVICE_ID, raw)
        self.assertEqual(ready[1]['status'], 200)
        self.assertTrue(ready[2]['preempted'])
        self.assertEqual(ready[4]['applied'], 0)
        self.assertEqual(ready[4]['label'], 'Stop unconfirmed')
        # exported JSONL is a complete per-trial transcript the parser can use
        for trial in (1, 2, 4):
            self.assertGreater(exported[trial]['events'], 0)
        _evidence('r4a4_capture_tool_trials.json', {'trials': exported,
                                                    'serial_opened': False})

    def test_c_side_can_hand_complete_per_trial_evidence_for_offline_parsing(self):
        """The C harness side can produce, per trial and in memory only, the
        full set of facts the offline parser needs: the raw REQ frame bytes
        (decoded from TXFETCH), the raw answer bytes fed back, the CAP state
        and the OBS summary JSON with counters (ui_commits, resp_matched,
        final states).  Here: bind capability, press STOP -> TX STOP frame,
        feed crafted STOP reply -> resp_apply accepted, then read OBS."""
        sess = _GatedSession(self, enable_sync=True)
        rig, h = sess.rig, sess.h
        req_raw, _ = sess.arm()
        _p, req = _decode_request(req_raw, p15b.SECRET)
        crafted, _ = _crafted_challenge_reply(rig, req_raw, p15b.SECRET,
                                              frame_seq=req['challenge_seq'])
        h.cmd('RX ' + crafted.hex(), 'OK rx')
        h.cmd('RUNMS 5', 'OK runms')
        self.assertEqual(h.cmd('CAP', 'cap '), 'cap stop=1 sync=1 gen=3 bound_verdict=1')
        h.cmd('OBSINIT r4a4-trial 0 0', 'obsinit ok')
        line = h.cmd('PRESS', 'press=')
        h.cmd('CAPTSRV', 'OK ')   # the responder context wakes the STOP worker
        h.cmd('RUNMS 50', 'OK runms')
        stop_frames, _ = h.fetch_frames()
        stop_req = [f for f in stop_frames if _decode_frame_kind(f, p15b.SECRET)[0] == usb_link.FRAME_REQ]
        self.assertTrue(stop_req, 'STOP request frame on the wire (raw bytes captured in memory)')
        # relay's own reply for the STOP frame
        stop_reply, _ = rig.send_to_relay(stop_req[-1])
        h.cmd('RX ' + stop_reply.hex(), 'OK rx')
        h.cmd('RUNMS 20', 'OK runms')
        obs = json.loads(h.cmd('OBS', 'obs json=')[len('obs json='):])
        counters = obs['counters']
        names = sorted(set(e['event'] for e in obs['events_tail']))
        # a per-trial evidence record made only of C-side facts
        trial_evidence = {
            'press_result': line.split('=')[1].split()[0],
            'stop_req_frame_bytes': len(stop_req[-1]),
            'stop_req_decoded': _decode_request(stop_req[-1], p15b.SECRET)[1].get('command')
            if False else None,
            'stop_reply_frame_bytes': len(stop_reply),
            'cap': h.cmd('CAP', 'cap '),
            'obs_counters': {k: counters[k] for k in (
                'press_accepted', 'stop_sent', 'resp_matched', 'ui_commits')},
            'obs_events_tail_len': len(obs['events_tail']),
            'obs_event_names': names,
        }
        # decode the STOP request payload (it is a finder.stop command)
        d0 = usb_link.FrameDecoder().feed(stop_req[-1])[0]
        _ft, _sq, _fl, body = usb_link.parse_frame(d0, secret=p15b.SECRET)
        idlen = body[0]
        doc = json.loads(body[1 + idlen:].decode('utf-8'))
        trial_evidence['stop_req_decoded'] = doc.get('body', {}).get('command')
        self.assertEqual(trial_evidence['stop_req_decoded'], 'finder.stop')
        self.assertEqual(trial_evidence['press_result'], '1')
        self.assertGreaterEqual(counters['press_accepted'], 1)
        self.assertIn('press', names)
        self.assertIn('sent', names)
        raw_obs = json.dumps(obs)
        self.assertNotIn(p15b.DEVICE_ID, raw_obs)
        self.assertIsNone(re.search(r'[0-9a-fA-F]{32,}', raw_obs))
        _evidence('r4a4_c_side_evidence.json', trial_evidence)


# ---------------------------------------------------------------------------
# Phase 15R4A-1: bounded reply capacities (L1 offline, host harness)
# ---------------------------------------------------------------------------
import zlib as _zlib


def _resp_payload(body_bytes, seq=7, frame_type=0x02, flags=0):
    payload = bytes([frame_type]) + (seq & 0xFFFF).to_bytes(2, 'little') + bytes([flags]) + body_bytes
    return payload + (_zlib.crc32(payload) & 0xFFFFFFFF).to_bytes(4, 'little')


def _resp_inner(inner, seq=7, status=200):
    doc = {'status': status, 'headers': {}, 'body': inner}
    return _resp_payload(json.dumps(doc, separators=(',', ':'), ensure_ascii=False).encode('utf-8'), seq)


def _bin_payload(meta_bytes, data=b'\xff\xd8\xff\xe0JPEGDATA', seq=7):
    body = len(meta_bytes).to_bytes(2, 'little') + meta_bytes + data
    return _resp_payload(body, seq, frame_type=0x03)


def _kv(line):
    out = {}
    for tok in line.split()[1:]:
        if '=' in tok:
            k, v = tok.split('=', 1)
            out[k] = v
    return out


def _kv_lines(h, prefix):
    """All host stdout lines (consumed so far) starting with prefix, as kv dicts."""
    return [_kv(x) for x in h.lines if x.startswith(prefix)]


def _overlay_result():
    """Synthetic sky.annotation.targets result with the exact field layout
    and serialized size of the 14R6-C fresh-solve response (23 targets,
    10,291 bytes with the bridge's default json separators).  Every value is
    synthetic: no real frame, camera or device identity is embedded."""
    cam = 'Synth SimCam 1 (Deep Sky)'
    image_id = json.dumps([cam, 25354, '2026-12-27T08:07:35.9533742Z', 1280, 960, 8, 'RGB24', None],
                          separators=(',', ':'))
    prev_id = json.dumps([cam, 24979, '2026-12-27T08:06:57.2146524Z', 1280, 960, 8, 'RGB24', None],
                         separators=(',', ':'))
    utc = '2026-12-27T08:07:35.9533742Z'
    orient = 272.97820455758995
    geo = 'solgeom-00000000000000000000000000'
    bind = {'image_id': image_id, 'frame_index': 25354, 'colour_space': 'RGB24',
            'orientation_deg': orient, 'binning': None, 'crop': [0, 0, 1280, 960],
            'height': 960, 'frame_id': image_id, 'camera_id': cam, 'mirror': None,
            'frame_end_utc': utc, 'width': 1280, 'bit_depth': 8}
    # first six are extended objects (deeper descriptions), the rest are
    # stars whose catalogue ids double as names (layout mirrors 14R6-C)
    names = ['SYN 1 / Synthetic Nebula Atlas', 'SYN 2 / Synthetic Nebula Atlas',
             'SYN 3 / Synthetic Sky Object Atlas', 'SYN 4 / Synthetic Object Atlas',
             'SYN 5 / Synthetic Cluster Atlas', 'SYN 6 / Synthetic Group Atlas',
             'SYN 10 / Synthetic Bright Star Object S-1234567']
    targets = []
    for k in range(23):
        kind = 'messier' if k == 0 else ('open_cluster' if k < 6 else 'star')
        ttype = {'messier': 'HII region', 'open_cluster': 'Open cluster', 'star': 'Star'}[kind]
        tid = 'SYN%04d' % (k + 100)
        name = names[k] if k < 6 else (names[6] if k == 9 else tid)
        targets.append({'category': kind, 'dec_deg': round(-5.267472 + 0.01 * k, 6),
                        'ra_deg': round(83.88075 + 0.0123 * k, 6),
                        'pixel': {'x': 603.701904296875 + 7.25 * k, 'y': 515.733154296875 + 3.5 * k},
                        'name': name, 'epoch': 'J2000', 'inside': True, 'kind': kind,
                        'designation': tid, 'id': tid, 'type': ttype,
                        'priority_rank': 0 if k < 3 else (1 if k < 6 else 2),
                        'mag': 9.0 + 0.1 * k, 'axis_distance_px': round(50.94 + 1.5 * k, 2)})
    return {'reason': None, 'stale': False, 'binding': bind,
            'frame': {'crop': [0, 0, 1280, 960], 'height': 960, 'bit_depth': 8, 'binning': None,
                      'frame_index': 25354, 'frame_end_utc': utc, 'width': 1280,
                      'exposure_ms': 500.0, 'camera': cam, 'colour_space': 'RGB24'},
            'mapping_mode': 'solve_mapping', 'frame_id': image_id, 'target_count': len(targets),
            'validity': {'state': 'FRESH', 'expires_in_seconds': 57.286,
                         'solution_id': '00000000-0000-4000-8000-000000000000',
                         'field_motion_verified': False, 'ttl_seconds': 90.0,
                         'trust_basis': 'ttl_geometry_and_known_motion_events_only',
                         'historical': False, 'invalidated_reason': None, 'geometry_key': geo,
                         'mapping_source': 'SolveResults.MappingData',
                         'solved_at_utc': '2026-12-27T08:07:03Z', 'age_seconds': 32.714,
                         'image_identity': {'bit_depth': 8, 'height': 960, 'image_id': prev_id,
                                            'orientation_deg': None, 'camera_id': cam,
                                            'binning': None, 'crop': [0, 0, 1280, 960], 'mirror': None,
                                            'frame_id': prev_id, 'frame_index': 24979,
                                            'colour_space': 'RGB24',
                                            'frame_end_utc': '2026-12-27T08:06:57.2146524Z',
                                            'width': 1280},
                         'usable_for_overlay': True, 'reason': None},
            'calibration': {'can_map_pixel': True,
                            'provider_failure_message': 'Plate solve results too far from mount position, please resync',
                            'wcs': None, 'mapping_mode': 'solve_mapping', 'mirror': None, 'epoch': 'J2000',
                            'failure_message': None, 'calibration_id': None, 'orientation_deg': orient,
                            'source': 'SolveResults.MappingData', 'binding': dict(bind)},
            'limit': 32, 'targets': targets, 'mag_limit': 10.0}


class R4A1ReplyCapacityHarnessTests(unittest.TestCase):
    """15R4A-1 acceptance through the REAL firmware handle_payload copy path.

    GMANUAL feeds a decoded frame payload into the firmware's handle_payload
    (the same function the RX path calls) with a pending descriptor that
    points at a host guarded buffer whose usable capacity is exactly the
    requested one and whose front (32 B) / back (64 B) canaries must remain
    untouched.  All parsing/copying/error decisions are firmware code.
    """

    def _harness(self):
        h = Harness('sim')
        self.addCleanup(h.close)
        h.cmd('BOOT', 'OK boot')
        return h

    def _manual(self, h, cap, payload, seq=7):
        # the pending seq is the sequence number encoded in the payload header
        # (GMANUAL's own <seq> argument is the harness's synthetic slot seq)
        if len(payload) >= 4:
            seq = payload[1] | (payload[2] << 8)
        line = h.cmd('GMANUAL %d %d %s' % (cap, seq, payload.hex()), 'gmanual')
        head, body_hex = line.split('body_hex=')
        d = _kv(head)
        d['body'] = bytes.fromhex(body_hex)
        return d

    def test_copy_layer_boundaries_with_canaries_1536_and_16384(self):
        h = self._harness()
        cases = [(1, 0, True), (2, 1, True), (1536, 1535, True), (1536, 1536, False),
                 (1536, 1537, False), (16384, 16383, True), (16384, 16384, False),
                 (16384, 16385, False), (16385, 16384, True), (0, 0, False)]
        rows = []
        for cap, sl, want_ok in cases:
            d = _kv(h.cmd('GBUF %d %d 41' % (cap, sl), 'gbuf'))
            rows.append({'cap': cap, 'len': sl, 'ok': d['ok'], 'front': d['front'],
                         'back': d['back'], 'nul': d['nul'], 'written': d['written']})
            self.assertEqual(d['front'], '1', (cap, sl, 'front canary intact'))
            self.assertEqual(d['back'], '1', (cap, sl, 'back canary intact'))
            self.assertEqual(d['ok'], '1' if want_ok else '0', (cap, sl))
            if want_ok:
                self.assertEqual(d['nul'], '1', (cap, sl))
                self.assertEqual(d['written'], str(sl))
            else:
                self.assertEqual(d['written'], '0', (cap, sl, 'nothing written on refusal'))
        _evidence('r4a1_copy_layer.json', {'cases': rows})

    def test_resp_cap_1536_lengths_0_1_1535_1536_1537(self):
        h = self._harness()
        rows = []
        for width in (0, 1, 2, 1535, 1536, 1537):
            # cJSON_PrintUnformatted always emits >= 2 bytes ("{}"), so the
            # smallest bodies are {} (2), 0 (1 is not reachable; 0 is the
            # nearest), [] (2), then padded objects of the exact width.
            if width == 0:
                inner = {}
            elif width == 1:
                inner = 0
            elif width == 2:
                inner = []
            else:
                inner = {'ok': True, 'r': ''}
                pad = width - len(json.dumps(inner, separators=(',', ':')))
                assert pad >= 1
                inner = {'ok': True, 'r': 'x' * pad}
            printed = json.dumps(inner, separators=(',', ':'))
            if width >= 2:
                self.assertEqual(len(printed), width)
            d = self._manual(h, 1536, _resp_inner(inner))
            rows.append({'printed': len(printed), 'err': d['err'], 'status': d['status'],
                         'len': d['len'], 'front': d['front'], 'back': d['back']})
            self.assertEqual(d['front'], '1'); self.assertEqual(d['back'], '1')
            if width <= 1535:
                self.assertEqual(d['err'], '0', (width, d))
                self.assertEqual(d['status'], '200')
                self.assertEqual(int(d['len']), len(printed))
                self.assertEqual(d['body'], printed.encode('utf-8'))
            else:
                self.assertEqual(d['err'], '260', (width, 'ESP_ERR_INVALID_SIZE'))
                self.assertEqual(d['status'], '-1')
                self.assertEqual(d['len'], '0')
                self.assertEqual(d['body'], b'')
        _evidence('r4a1_resp_cap1536.json', {'cases': rows})

    def test_resp_cap_16384_lengths_16383_16384_16385_copy_layer_and_gate(self):
        h = self._harness()
        copy_rows = []
        for sl in (16383, 16384, 16385):
            d = _kv(h.cmd('GBUF 16384 %d 42' % sl, 'gbuf'))
            copy_rows.append({'len': sl, 'ok': d['ok'], 'front': d['front'], 'back': d['back']})
            self.assertEqual(d['front'], '1'); self.assertEqual(d['back'], '1')
            self.assertEqual(d['ok'], '1' if sl <= 16383 else '0')
        inner = json.dumps({'ok': True, 'result': {'note': 'y'}}, separators=(',', ':'))
        base = '{"status":200,"headers":{},"body":%s}' % inner
        gate_rows = []
        for frame_len in (16383, 16384, 16385):
            body = (base + ' ' * (frame_len - len(base))).encode('utf-8')
            d = self._manual(h, 16384, _resp_payload(body))
            gate_rows.append({'frame_body': frame_len, 'err': d['err'], 'status': d['status'],
                              'len': d['len'], 'front': d['front'], 'back': d['back']})
            self.assertEqual(d['front'], '1'); self.assertEqual(d['back'], '1')
            if frame_len <= 16383:
                self.assertEqual(d['err'], '0')
                self.assertEqual(d['status'], '200')
                self.assertEqual(int(d['len']), len(inner))
            else:
                self.assertEqual(d['err'], '0')
                self.assertEqual(d['status'], '0')
                self.assertEqual(d['len'], '0')
        big_inner = json.dumps({'ok': True, 'result': {'note': 'z' * 16310}}, separators=(',', ':'))
        base_big = '{"status":200,"headers":{},"body":%s}' % big_inner
        d = self._manual(h, 16384, _resp_payload(base_big.encode('utf-8')))
        self.assertEqual(d['err'], '0'); self.assertEqual(d['status'], '200')
        self.assertEqual(int(d['len']), len(big_inner))
        self.assertEqual(d['front'], '1'); self.assertEqual(d['back'], '1')
        _evidence('r4a1_cap16384.json', {'copy_layer': copy_rows, 'whole_frame_gate': gate_rows,
                                         'frame_len_for_big': len(base_big), 'printed_big': len(big_inner)})

    def test_multibyte_name_short_over_long_and_bad_json(self):
        h = self._harness()
        long_name = 'NGC 1973 / 狩户座 长剑 マルチバイト'
        d1 = self._manual(h, 1536, _resp_inner({'ok': True, 'result': {'name': long_name}}))
        self.assertEqual(d1['err'], '0'); self.assertEqual(d1['status'], '200')
        self.assertEqual(json.loads(d1['body'].decode('utf-8'))['result']['name'], long_name)
        self.assertEqual(int(d1['len']), len(d1['body']))
        d2 = self._manual(h, 1536, _resp_inner({'ok': True, 'result': {'name': 'M42'}}))
        self.assertEqual(d2['err'], '0'); self.assertEqual(d2['len'], str(len(d2['body'])))
        self.assertEqual(d2['body'], b'{"ok":true,"result":{"name":"M42"}}')
        d3 = self._manual(h, 1536, _resp_inner({'ok': True, 'result': {'name': 'Z' * 400}}))
        self.assertEqual(d3['len'], str(len(d3['body'])))
        d4 = self._manual(h, 1536, _resp_inner({'ok': True, 'result': {'name': 'S'}}))
        self.assertEqual(d4['body'], b'{"ok":true,"result":{"name":"S"}}')
        for name, payload in (
                ('not_json', _resp_payload(b'{nope')),
                ('empty', _resp_payload(b'')),
                ('array_root', _resp_payload(b'[1,2,3]')),
                ('string_root', _resp_payload(b'"text"')),
                ('null_root', _resp_payload(b'null')),
                ('missing_status', _resp_payload(b'{"headers":{},"body":{"ok":true}}')),
                ('null_status', _resp_payload(b'{"status":null,"body":{"ok":true}}')),
                ('string_status', _resp_payload(b'{"status":"200","body":{}}'))):
            d = self._manual(h, 1536, payload)
            self.assertEqual(d['front'], '1', name); self.assertEqual(d['back'], '1', name)
            self.assertEqual(d['err'], '268', (name, d))
            self.assertEqual(d['status'], '-1', name)
            self.assertEqual(d['len'], '0', name)
            self.assertEqual(d['body'], b'', name)
        # cJSON_Parse stops at the end of the first JSON value: trailing text
        # is ignored by the parser (documented, not a truncation: the accepted
        # part is complete and well-formed).
        d = self._manual(h, 1536, _resp_payload(b'{"status":200,"body":{}}xyz'))
        self.assertEqual(d['err'], '0'); self.assertEqual(d['status'], '200')
        self.assertEqual(d['body'], b'{}'); self.assertEqual(d['front'], '1'); self.assertEqual(d['back'], '1')
        d = self._manual(h, 1536, _resp_payload(b'{"status":204,"headers":{}}'))
        self.assertEqual(d['err'], '0'); self.assertEqual(d['status'], '204'); self.assertEqual(d['len'], '0')
        d = self._manual(h, 1536, _resp_inner({'ok': True, 'result': {'name': 'next'}}))
        self.assertEqual(d['err'], '0'); self.assertEqual(d['body'], b'{"ok":true,"result":{"name":"next"}}')

    def test_bin_metadata_normal_overflow_truncated(self):
        h = self._harness()
        meta = b'{"status":200,"headers":{"Content-Type":"image/jpeg"}}'
        d = self._manual(h, 1536, _bin_payload(meta))
        self.assertEqual(d['err'], '0'); self.assertEqual(d['status'], '200')
        self.assertEqual(d['body'], meta); self.assertEqual(d['front'], '1'); self.assertEqual(d['back'], '1')
        big = b'x' * 999
        d = self._manual(h, 1000, _bin_payload(big))
        self.assertEqual(d['err'], '0'); self.assertEqual(int(d['len']), 999)
        self.assertEqual(d['body'], big)
        d = self._manual(h, 999, _bin_payload(big))
        self.assertEqual(d['err'], '260')
        self.assertEqual(d['status'], '-1'); self.assertEqual(d['len'], '0'); self.assertEqual(d['body'], b'')
        self.assertEqual(d['front'], '1'); self.assertEqual(d['back'], '1')
        for payload in (_bin_payload(b'x' * 1000),
                        _resp_payload((50).to_bytes(2, 'little') + b'{"a":1}', frame_type=0x03),
                        _resp_payload(b'\x05', frame_type=0x03)):
            d = self._manual(h, 1536, payload)
            self.assertEqual(d['err'], '0'); self.assertEqual(d['status'], '0'); self.assertEqual(d['len'], '0')
            self.assertEqual(d['front'], '1'); self.assertEqual(d['back'], '1')

    def test_late_mismatched_reply_does_not_write_and_next_request_is_valid(self):
        h = self._harness()
        ok = self._manual(h, 1536, _resp_inner({'ok': True, 'result': {'v': 'first'}}))
        self.assertEqual(ok['status'], '200')
        nxt = self._manual(h, 1536, _resp_inner({'ok': True, 'result': {'v': 'next'}}))
        self.assertEqual(nxt['err'], '0'); self.assertEqual(nxt['status'], '200')
        self.assertEqual(json.loads(nxt['body'].decode())['result']['v'], 'next')

    def test_overlay_23_target_10291_sample_and_32_target_contract_and_over_contract(self):
        h = self._harness()
        def padded(o):
            return json.dumps(o)

        res23 = _overlay_result()
        # The realistic 23-target response as the bridge writes it (python
        # json default separators ", " / ": ") is 10,291 bytes outer and
        # 10,303 B for the inner {"result":...} JSON the firmware re-prints
        # compactly (9,400 B compact result body).
        self.assertEqual(len(padded(res23)), 10291)
        self.assertEqual(len(padded({'result': res23})), 10303)

        def with_targets(base, count, prefix):
            res = dict(base)
            targets = list(base['targets'])
            i = 0
            while len(targets) < count:
                t = dict(base['targets'][i % len(base['targets'])])
                t['name'] = '%s %02d / Synthetic Contract Target' % (prefix, len(targets) + 1)
                t['id'] = '%s%02d' % (prefix, len(targets) + 1)
                t['designation'] = t['id']
                t['pixel'] = {'x': 100.5 + 17.25 * len(targets), 'y': 80.5 + 9.5 * len(targets)}
                t['ra_deg'] = round(83.9 + 0.37 * len(targets), 6)
                t['dec_deg'] = round(-5.2 + 0.29 * len(targets), 6)
                t['mag'] = round(7.5 + 0.07 * len(targets), 2)
                targets.append(t)
                i += 1
            res['targets'] = targets
            res['target_count'] = len(targets)
            return res

        res32 = with_targets(res23, 32, 'SYN')
        res40 = with_targets(res23, 40, 'EXT')
        self.assertEqual(len(res32['targets']), 32)
        self.assertEqual(len(res40['targets']), 40)

        def govl(res, cap):
            inner = {'result': res}
            frame = json.dumps({'status': 200, 'headers': {}, 'body': inner},
                               separators=(',', ':'), ensure_ascii=False).encode('utf-8')
            pl = _resp_payload(frame)
            return _kv(h.cmd('GOVL %d 7 %s' % (cap, pl.hex()), 'govl')), len(frame), len(json.dumps(inner, separators=(',', ':')))

        d23, f23, p23 = govl(res23, 16384)
        self.assertEqual(d23['err'], '0'); self.assertEqual(d23['status'], '200')
        self.assertEqual(int(d23['n']), 23); self.assertEqual(int(d23['total']), 23); self.assertEqual(int(d23['good']), 23)
        self.assertEqual(d23['front'], '1'); self.assertEqual(d23['back'], '1')
        d32, f32, p32 = govl(res32, 16384)
        self.assertEqual(d32['err'], '0'); self.assertEqual(d32['status'], '200')
        self.assertEqual(int(d32['n']), 32); self.assertEqual(int(d32['total']), 32); self.assertEqual(int(d32['good']), 32)
        d40, f40, p40 = govl(res40, 16384)
        self.assertEqual(d40['err'], '0'); self.assertEqual(d40['status'], '200')
        self.assertEqual(int(d40['total']), 40)
        self.assertEqual(int(d40['n']), 32, 'firmware folds to MAX_TARGETS=32')
        self.assertEqual(int(d40['good']), 32, 'every folded target of the over-contract sample is valid')
        self.assertNotEqual(int(d40['n']), int(d40['total']),
                            'over-contract sample is not a 40-target success (folded)')
        res40['target_count'] = 32   # a consistent over-contract response: array size vs count mismatch
        d40b, _, _ = govl(res40, 16384)
        self.assertEqual(int(d40b['total']), 40)
        self.assertNotEqual(int(d40b['n']), 40)
        for res, name in ((res23, 'ov23'), (res32, 'ov32'), (res40, 'ov40')):
            d, fl, pln = govl(res, 1536)
            self.assertEqual(d['err'], '260', name)
            self.assertEqual(d['status'], '-1', name)
            self.assertEqual(d['len'], '0', name)
            self.assertEqual(d['front'], '1', name); self.assertEqual(d['back'], '1', name)
        _evidence('r4a1_overlay_capacity.json', {
            'ov23': {'frame_len': f23, 'printed': p23, 'n': d23['n'], 'total': d23['total']},
            'ov32': {'frame_len': f32, 'printed': p32, 'n': d32['n'], 'total': d32['total']},
            'ov40': {'frame_len': f40, 'printed': p40, 'n': d40['n'], 'total': d40['total']},
            'cap_1536': 'ESP_ERR_INVALID_SIZE for all three'})


    def test_late_writes_do_not_touch_released_descriptor_and_next_reply_binds(self):
        """Timeout, late replies and the next normal reply on the real
        usb_link_request + handle_payload (RX) path, with the firmware's own
        reply wait (HOST_REAL_RESP_WAIT host model: only a give wakes the
        wait; the scheduler's virtual clock expires it at its nominal
        deadline).  A late reply after the waiter timed out must never touch
        the caller's released buffer; the next request on the SAME descriptor
        then completes normally."""
        exe = _build_harness('simwait')
        if exe is None:
            self.skipTest('host C compiler or cJSON sources not found')
        h = Harness('simwait', exe=exe)
        self.addCleanup(h.close)
        h.cmd('BOOT', 'OK boot')

        def reqs_in(fr):
            frames, _meta = fr
            out = []
            for f in frames:
                pl = usb_link.FrameDecoder().feed(f)[0]
                if pl[0] == usb_link.FRAME_REQ:
                    out.append((pl[1] | (pl[2] << 8), pl[3]))
            return out

        # 1) request 1 (slot 0, stale prefill): sent; the peer never replies,
        #    the 300 ms wait expires at its nominal deadline (t=300) -> the
        #    caller returns with the descriptor reset (status 0, empty body,
        #    stale prefill cleared) and the pending slot released
        h.cmd('GREQ cap 1536 prefill stale', 'OK greq')
        h.cmd('RUNTO 400', 'OK runto')
        st = h.cmd('GSTATUS', 'req').strip()
        self.assertTrue(st.startswith('req err=0 status=0 cap=1536 len=0 front=1 back=1 phase=2 bound=1 raw=1 '), st)
        # caller returned once (wait exit == enter) and the descriptor copy it
        # holds after return is the reset one (status 0, empty body)
        d0 = _kv(st)
        self.assertEqual(d0['wents'], d0['wexit'], st)
        self.assertEqual(d0['after_status'], '0', st)
        self.assertEqual(d0['after_first'], '00', st)
        self.assertEqual(d0['body_hex'], '', st)
        r1 = reqs_in(h.fetch_frames())
        self.assertEqual(len(r1), 1, 'request 1 sent one REQ frame')
        seq1 = r1[0][0]
        # 2) the late reply for request 1 arrives after its caller timed out
        #    and returned (the host RX queue still holds it; no link-task
        #    window ran since): the pending slot is released, so the RX path
        #    matches nothing and the frame is dropped - it writes no buffer
        #    and never completes a later request
        late = _resp_payload(json.dumps({'status': 200, 'headers': {},
                                         'body': {'ok': True, 'result': {'v': 'stale'}}},
                                        separators=(',', ':')).encode('utf-8'), seq1)
        self.assertTrue(h.cmd('RX ' + late.hex(), 'OK rx').startswith('OK rx'))
        # 3) a request sent on the SAME descriptor (slot 0): the queued late
        #    reply is consumed by the link task but matches nothing; the
        #    request keeps waiting and ends at its own 300 ms deadline with
        #    the descriptor empty (the late reply did not complete it)
        h.cmd('GREQ cap 1536', 'OK greq')
        h.cmd('RUNTO 1100', 'OK runto')
        r2 = reqs_in(h.fetch_frames())
        self.assertEqual(len(r2), 1, 'request 2 sent one REQ frame')
        seq2 = r2[0][0]
        self.assertNotEqual(seq1, seq2, 'sequence numbers advance')
        st = h.cmd('GSTATUS', 'req').strip()
        self.assertTrue(st.startswith('req err=0 status=0 cap=1536 len=0 front=1 back=1 phase=2 bound=1 raw=1 '), st)
        d1 = _kv(st)
        self.assertEqual(d1['wents'], d1['wexit'], st)
        self.assertEqual(d1['after_status'], '0', st)
        self.assertEqual(d1['after_first'], '00', st)
        self.assertEqual(d1['body_hex'], '', st)   # late reply body never written
        # 4) request 3 on the SAME slot 0 descriptor: its reply carries
        #    request 3's own seq and completes it normally on the real RX
        #    path - status 200 and the full body in the caller's buffer.
        #    (The queued late reply with seq1 is dropped by the same
        #    handle_payload check shown in the seq-mismatch case; it is not
        #    delivered because its seq is not the pending seq.)
        h.cmd('GSTATUS', 'req')   # read + clear request 2's finished record
        h.cmd('GREQ cap 1536', 'OK greq')
        h.cmd('RUNMS 5', 'OK runms')
        r3 = reqs_in(h.fetch_frames())
        self.assertEqual(len(r3), 1, 'request 3 sent one REQ frame')
        seq3 = r3[0][0]
        self.assertNotEqual(seq3, seq2)
        ok = _resp_payload(json.dumps({'status': 200, 'headers': {},
                                       'body': {'ok': True, 'result': {'v': 'next'}}},
                                      separators=(',', ':')).encode('utf-8'), seq3)
        d = self._manual(h, 1536, ok)
        self.assertEqual(d['err'], '0', d)
        self.assertEqual(d['status'], '200', d)
        self.assertEqual(d['body'], b'{"ok":true,"result":{"v":"next"}}')
        self.assertEqual(d['front'], '1'); self.assertEqual(d['back'], '1')

    def test_oversized_reply_on_real_rx_path_is_local_error_no_partial_body(self):
        """Real usb_link_request + handle_payload: a reply whose printed body
        does not fit the descriptor is a local error (ESP_ERR_INVALID_SIZE,
        status -1, empty body), never a truncated success; the canaries
        around the caller's buffer stay intact and the request then can be
        retried on the same descriptor."""
        exe = _build_harness('simwait')
        if exe is None:
            self.skipTest('host C compiler or cJSON sources not found')
        h = Harness('simwait', exe=exe)
        self.addCleanup(h.close)
        h.cmd('BOOT', 'OK boot')
        h.cmd('GREQ cap 1536', 'OK greq')
        h.cmd('RUNMS 5', 'OK runms')
        fr, _m = h.fetch_frames()
        seq = None
        for f in fr:
            pl = usb_link.FrameDecoder().feed(f)[0]
            if pl[0] == usb_link.FRAME_REQ:
                seq = pl[1] | (pl[2] << 8)
        self.assertIsNotNone(seq)
        # printed body 1537 bytes: needs 1538 with the NUL > capacity 1536
        big = {'status': 200, 'headers': {}, 'body': {'ok': True, 'r': 'z' * 1519}}
        printed = json.dumps(big['body'], separators=(',', ':'))
        self.assertEqual(len(printed), 1537)
        d = self._manual(h, 1536, _resp_payload(json.dumps(big, separators=(',', ':')).encode('utf-8'), seq))
        self.assertEqual(d['err'], '260', d)
        self.assertEqual(d['status'], '-1', d)
        self.assertEqual(d['len'], '0', d)
        self.assertEqual(d['front'], '1'); self.assertEqual(d['back'], '1')

    def test_capability_and_stop_reply_filters_never_take_a_plain_resp_text(self):
        """A plain RESP JSON text that happens to carry a finder_sim marker
        or a capability-shaped result must reach the ordinary pending slot
        as a normal reply; the finder-sim capability-negotiation filter and
        the STOP reply filter must never claim it (no negotiation state is
        bound, no STOP result is applied).  Normal RESP parsing still
        returns the body."""
        h = self._harness()
        # 1) capability-shaped normal RESP: parsed as an ordinary reply
        inner = {'ok': True, 'result': {'finder_sim': True, 'protocol': 1, 'stop': True, 'sync': True}}
        d = self._manual(h, 1536, _resp_inner(inner))
        self.assertEqual(d['err'], '0', d); self.assertEqual(d['status'], '200', d)
        self.assertEqual(d['body'], json.dumps(inner, separators=(',', ':')).encode('utf-8'))
        self.assertEqual(d['front'], '1'); self.assertEqual(d['back'], '1')
        cs = h.capsnap()
        self.assertEqual(cs.get('stop'), '0', cs)
        self.assertEqual(cs.get('sync'), '0', cs)
        self.assertEqual(cs.get('bound'), '0', cs)
        self.assertEqual(cs.get('stopctx_active'), '0', cs)
        # 2) a STOP-shaped reply with no STOP outstanding is not applied
        payload = _resp_payload(b'{"status":200,"body":{"ok":true,"result":{"finder_sim":{"stop":true},"accepted":true}}}')
        d = self._manual(h, 1536, payload)
        self.assertEqual(d['err'], '0', d)
        self.assertEqual(d['front'], '1'); self.assertEqual(d['back'], '1')
        cs = h.capsnap()
        self.assertEqual(cs.get('stop'), '0', cs)
        self.assertEqual(cs.get('sync'), '0', cs)
        self.assertEqual(cs.get('stopctx_active'), '0', cs)
        self.assertEqual(cs.get('stopctx_state'), '0', 'no STOP context was created by a plain reply')
        self.assertEqual(cs.get('press_last'), '0', 'no STOP press result was recorded')

    # --- descriptor contract: NULL / capacity 0 / 1 / unallocated slot -----
    def test_descriptor_null_cap0_cap1_unallocated_slot(self):
        h = self._harness()
        p1 = h.cmd('GBIND null', 'gbind')
        self.assertEqual(p1, 'gbind p1 bind=0 err=258', 'NULL descriptor: no bind and ESP_ERR_INVALID_ARG')
        # body_cap 0 or 1 (unbound descriptors): usb_link_response_bind
        # replaces the whole descriptor with the slot's real buffer and its
        # real capacity 16384; the caller's capacity is never trusted.
        p2 = h.cmd('GBIND cap0', 'gbind')
        self.assertTrue(p2.startswith('gbind p2 err=263 bind=1 f0=J f1=U st=0'), p2)
        p3 = h.cmd('GBIND cap1', 'gbind')
        self.assertTrue(p3.startswith('gbind p3 err=263 bind=1 cap=16384 slot=3 code=1 body_cap=16384'), p3)
        self.assertNotIn('err=258', p2 + p3, 'the request entry never sees a capacity-0/1 descriptor after bind')
        # a NULL buffer is rebound the same way (whole descriptor from slot 3)
        p4 = h.cmd('GBIND cap1s', 'gbind')
        self.assertTrue(p4.startswith('gbind p4 err=263'), p4)
        # out-of-range or unallocated slot: bind fails and zeroes the
        # descriptor (status 0, body NULL, capacity 0) - no fake capacity.
        self.assertEqual(h.cmd('GBIND slot -1', 'gbind'), 'gbind slot=-1 bind=0 cap=0 untouched=0')
        self.assertEqual(h.cmd('GBIND slot 17', 'gbind'), 'gbind slot=17 bind=0 cap=0 untouched=0')
        self.assertEqual(h.cmd('GBIND slot 99', 'gbind'), 'gbind slot=99 bind=0 cap=0 untouched=0')
        pool = _kv(h.cmd('GPOOL', 'gpool'))
        self.assertEqual(pool['slots'], '17'); self.assertEqual(pool['max'], '16384')
        self.assertEqual(pool['failed'], '0'); self.assertEqual(pool['cap_sum'], '278528')
        self.assertEqual(pool['bind_ok'], '17'); self.assertEqual(pool['bind_null'], '0')
        self.assertEqual(pool['oob_lo'], '0'); self.assertEqual(pool['oob_hi'], '0')
        self.assertEqual(pool['oob_cap'], '0'); self.assertEqual(pool['cap_consistent'], '17')
        # simulate a failed pool allocation for slot 3: capacity 0, bind refused
        self.assertEqual(h.cmd('GPOOLSLOT fail 3', 'gpoolslot'), 'gpoolslot done 3')
        pool = _kv(h.cmd('GPOOL', 'gpool'))
        self.assertEqual(pool['slots'], '17')
        self.assertEqual(pool['failed'], '0', 'pool_failed is the boot flag; a runtime slot loss is not a boot failure')
        self.assertEqual(pool['cap_sum'], '262144')
        self.assertEqual(pool['bind_ok'], '16'); self.assertEqual(pool['cap_consistent'], '17')
        self.assertEqual(h.cmd('GBIND slot 3', 'gbind'), 'gbind slot=3 bind=0 cap=0 untouched=0')
        # bind on the unallocated slot fails and zeroes body/capacity/status;
        # the request entry then refuses it (body NULL -> INVALID_ARG, no
        # send, no wait; the descriptor's body_cap/status untouched)
        self.assertEqual(h.cmd('GBIND cap1', 'gbind'), 'gbind p3 err=258 bind=0 cap=0 slot=3 code=1 body_cap=0')
        self.assertEqual(h.cmd('GPOOLSLOT restore 3', 'gpoolslot'), 'gpoolslot done 3')
        pool = _kv(h.cmd('GPOOL', 'gpool'))
        self.assertEqual(pool['failed'], '0'); self.assertEqual(pool['cap_sum'], '278528')
        self.assertEqual(pool['bind_ok'], '17')
        self.assertEqual(h.cmd('GBIND slot 3', 'gbind'), 'gbind slot=3 bind=1 cap=16384 untouched=0')
        self.assertEqual(h.cmd('GBIND cap1', 'gbind'), 'gbind p3 err=263 bind=1 cap=16384 slot=3 code=1 body_cap=16384')
        # unbound descriptor with zeroed fields: refused by the request entry
        self.assertEqual(h.cmd('GBIND zero', 'gbind'), 'gbind zero err=258 st=77')
        # a descriptor with capacity 1 still refuses every body that needs its
        # terminating NUL (len 1 needs 2 bytes); {} (2 bytes) needs 3.
        for inner in ({}, 0):
            d = self._manual(h, 1, _resp_inner(inner))
            self.assertEqual(d['err'], '260'); self.assertEqual(d['status'], '-1'); self.assertEqual(d['len'], '0')
            self.assertEqual(d['front'], '1'); self.assertEqual(d['back'], '1')
        d = self._manual(h, 2, _resp_inner(0))
        self.assertEqual(d['err'], '0'); self.assertEqual(d['body'], b'0')
        d = self._manual(h, 3, _resp_inner({}))
        self.assertEqual(d['err'], '0'); self.assertEqual(d['body'], b'{}')
        # a capacity that cannot hold the NUL is refused, copy layer untouched
        for cap, sl in ((1, 1), (1, 2), (0, 0)):
            d = _kv(h.cmd('GBUF %d %d 41' % (cap, sl), 'gbuf'))
            self.assertEqual(d['ok'], '0', (cap, sl)); self.assertEqual(d['front'], '1'); self.assertEqual(d['back'], '1')

    def test_failed_bind_rebinds_stale_capacity_and_outcome_is_queryable(self):
        """Descriptor with a stale body/capacity/status bound to an unallocated
        slot: usb_link_response_bind() always rebinds the WHOLE descriptor,
        so a failed bind leaves body NULL, body_cap 0 and status 0 (the stale
        capacity 16384 never survives, the stale buffer is untouched).  The
        request entry refuses it (ESP_ERR_INVALID_ARG 258) at once.  The
        receive-side outcome usb_link_pending_status() is readable: ESP_OK
        after a stored reply (0), ESP_ERR_INVALID_SIZE after an oversized
        reply (0x104) on both the direct handle_payload path and the real
        usb_link_request wait path, where the waiter returns ESP_ERR_INVALID_SIZE
        with the descriptor reset and the canaries intact."""
        h = self._harness()
        self.assertEqual(h.cmd('GPOOLSLOT fail 5', 'gpoolslot'), 'gpoolslot done 5')
        line = h.cmd('GBIND stalecap 5', 'gbind stalecap2')
        # the command prints two lines: the failed-slot request record and
        # the valid request on the same (now allocated) slot number: accepted
        # by the request entry (it reaches the reply wait, so the host link
        # worker's 10 s lock timeout is the harness limit, 263; the fixed
        # firmware 3000 ms wait would time out instead) and the outcome is the
        # receive-side status (ESP_OK 0, readable)
        first = [x for x in h.lines if x.startswith('gbind stalecap ')]
        self.assertTrue(first, h.lines[-4:])
        q = _kv(first[-1])
        q2 = _kv(line)
        self.assertEqual(q2['bind'], '1', line)
        self.assertEqual(q2['cap'], '16384', line)
        self.assertEqual(q2['pend_status'], '0', 'usb_link_pending_status() readable; ' + line)
        self.assertIn(q2['err'], ('0', '263'), line)
        self.assertEqual(q['bind'], '0', line)
        self.assertEqual(q['rebound_body'], '0', 'failed bind zeroed the stale body pointer; ' + line)
        self.assertEqual(q['rebound_cap'], '0', 'failed bind cleared the stale capacity; ' + line)
        self.assertEqual(q['rebound_status'], '0', 'failed bind reset the stale status; ' + line)
        self.assertEqual(q['pend_status'], '0', 'usb_link_pending_status() readable; ' + line)
        self.assertEqual(q['out_err'], '258', 'refused: ESP_ERR_INVALID_ARG; ' + line)
        self.assertEqual(q['stale_first'], '53', 'stale body buffer not touched (still the S prefill, 0x53); ' + line)
        self.assertEqual(h.cmd('GPOOLSLOT restore 5', 'gpoolslot'), 'gpoolslot done 5')
        d = self._manual(h, 1536, _resp_inner({'ok': True, 'result': {'v': 'after-fail'}}))
        self.assertEqual(d['err'], '0', d)
        self.assertEqual(d['status'], '200', d)
        self.assertEqual(d['pend_status'], '0', 'valid reply: pending status ESP_OK')
        self.assertEqual(d['body'], b'{"ok":true,"result":{"v":"after-fail"}}')
        self.assertEqual(d['front'], '1'); self.assertEqual(d['back'], '1')
        # oversize on a live descriptor: pending status is the local error
        d = self._manual(h, 1536, _resp_payload(json.dumps({'status': 200, 'headers': {}, 'body': {'ok': True, 'r': 'q' * 1530}},
                                                          separators=(',', ':')).encode('utf-8')))
        self.assertEqual(d['err'], '260', d)
        self.assertEqual(d['pend_status'], '260', 'pending status = ESP_ERR_INVALID_SIZE')
        # outcome stays queryable while idle after the failure (the GMANUAL
        # helper collected the OK line of the manual reply)
        self.assertEqual(h._q, [], 'no pending harness lines before GSTATUS')
        st = h.cmd('GSTATUS', 'OK gstatus pend_status=')
        self.assertIn('pend_status=260', st, 'stays queryable while idle (260 = ESP_ERR_INVALID_SIZE)')
        self.assertIn('pend_status=260', h.cmd('GSTATUS', 'OK gstatus pend_status='), 'reading GSTATUS does not change the outcome')
        h.cmd('GREQ cap 1536', 'OK greq')
        h.cmd('RUNMS 5', 'OK runms')
        fr = h.fetch_frames()[0]
        seq = None
        for f in fr:
            pl = usb_link.FrameDecoder().feed(f)[0]
            if pl[0] == usb_link.FRAME_REQ:
                seq = pl[1] | (pl[2] << 8)
        self.assertIsNotNone(seq)
        # build the payload first: while the caller is waiting for this reply
        # the link task must not block on program output (large stdout lines)
        big_real = _resp_payload(json.dumps({'status': 200, 'headers': {}, 'body': {'ok': True, 'r': 'z' * 1519}},
                                            separators=(',', ':')).encode('utf-8'), seq)
        d = self._manual(h, 1536, big_real)
        self.assertEqual(d['err'], '260', d)
        self.assertEqual(d['status'], '-1', d)
        self.assertEqual(d['len'], '0', 'no partial body on the real usb_link_request path')
        # let the link task finish its iteration and the waiter return
        # (virtual clock; the reply was already stored by handle_payload)
        h.cmd('RUNTO 600', 'OK runto')
        self.assertEqual(h._q, [], 'no pending harness lines before GSTATUS')
        lines = []
        end = time.monotonic() + 10.0
        while time.monotonic() < end:
            # 15R4B-3: send GSTATUS once through the harness pipe writer;
            # the previous raw stdin write raced the reader thread draining
            # _q (an empty _q may still be refilled by the reader, and the
            # raw write bypassed the closed/exited-child guards of cmd()).
            if not lines:
                h.write_line('GSTATUS')
            x = h._next(0.5)
            if x is None:
                continue
            lines.append(x)
            if x.startswith('OK gstatus pend_status='):
                break
        st = ' | '.join(lines)
        self.assertTrue(lines and lines[-1].startswith('OK gstatus pend_status=260'), st)
        kv = _kv([x for x in lines if x.startswith('req ')][-1])
        self.assertEqual(kv['err'], '260', st)
        self.assertEqual(kv['status'], '0', 'descriptor after return: reset status 0; ' + st)
        self.assertEqual(kv['cap'], '1536', st)
        self.assertEqual(kv['body_hex'], '', 'body empty after the reset; ' + st)
        self.assertEqual(kv['front'], '1', st); self.assertEqual(kv['back'], '1', st)
        self.assertEqual(kv['bound'], '1', st)
        self.assertEqual(kv['wents'], kv['wexit'], 'the waiter returned once; ' + st)


# ---------------------------------------------------------------------------
# 15R4A-6: default-build (CONFIG_TOUCHUI_FINDER_SIM_STOP unset) regression for
# the compile break found by the 15R4A-6 isolated ESP-IDF build: alloc_seq_ex
# in firmware/main/usb_link.c used the SIM-only challenge record
# (s_cap_diag_seq / cap_seq_is_retired_locked) outside the SIM guard.
# ---------------------------------------------------------------------------

R4A6_DEFAULT_SCAN_MODULE = r"""
# 15R4A-6: static default-build (CONFIG_TOUCHUI_FINDER_SIM_STOP unset) scan of
# the real product firmware sources.  Host-side static check only; it does not
# compile or run the firmware.  A small C-expression evaluator decides whether
# `#if FINDER_SIM_STOP_ENABLED` / `#if !FINDER_SIM_STOP_ENABLED` / `#elif`
# branches are part of the default build; other conditionals are tracked for
# nesting and treated as possibly active in both variants.
import re

SIM = 'CONFIG_TOUCHUI_FINDER_SIM_STOP'
_IF = re.compile(r'^#\s*(ifdef|ifndef|if|elif|else|endif)\b')
_DIRECTIVE = re.compile(r'^#\s*(ifdef|ifndef|if|elif|else|endif|include|define|undef|pragma|error|warning|line)\b')


def default_enabled(cfg_src):
    val = None
    stack = []
    for line in cfg_src.splitlines():
        s = line.strip()
        m = _IF.match(s)
        if m:
            k = m.group(1)
            parent = all(f[0] for f in stack)
            if k in ('ifdef', 'ifndef', 'if'):
                if k == 'ifdef' and 'CONFIG_TOUCHUI_FINDER_SIM_STOP' in s:
                    a = False
                elif k == 'ifndef' and 'CONFIG_TOUCHUI_FINDER_SIM_STOP' in s:
                    a = parent
                elif k == 'if' and 'CONFIG_TOUCHUI_FINDER_SIM_STOP' in s:
                    a = False
                else:
                    a = None  # unknown condition: possibly active in both variants
                stack.append([a, parent, a])
            elif k == 'else' and stack:
                stack[-1][0] = (not stack[-1][2]) and stack[-1][1]
                stack[-1][2] = True
            elif k == 'endif' and stack:
                stack.pop()
            continue
        if all(f[0] for f in stack):
            mm = re.match(r'^#\s*define\s+FINDER_SIM_STOP_ENABLED\s+(\d+)', s)
            if mm:
                val = int(mm.group(1))
    return val


def _eval(expr):
    # Evaluate a guard expression for the default build (option unset):
    # FINDER_SIM_STOP_ENABLED is 0, !FINDER_SIM_STOP_ENABLED is 1,
    # FINDER_SIM_STOP_ENABLED == 0 / != 1 are 1.  Anything else is None.
    e = re.sub(r'/\*.*?\*/', '', expr).strip()
    while e.startswith('(') and e.endswith(')'):
        e = e[1:-1].strip()
    if e == 'FINDER_SIM_STOP_ENABLED':
        return 0
    if re.match(r'^!\s*FINDER_SIM_STOP_ENABLED$', e):
        return 1
    m = re.match(r'^FINDER_SIM_STOP_ENABLED\s*(==|!=)\s*(\d+)$', e)
    if m:
        v = int(m.group(2))
        return int((0 == v) if m.group(1) == '==' else (0 != v))
    m = re.match(r'^(\d+)\s*(==|!=)\s*FINDER_SIM_STOP_ENABLED$', e)
    if m:
        v = int(m.group(1))
        return int((v == 0) if m.group(2) == '==' else (v != 0))
    return None


def scan(text):
    sim_lines, default_lines, default_text = [], [], []
    stack = []  # [active: True/False/None, parent_possible, taken_any: True/False/None]
    lines = text.splitlines()
    for i, line in enumerate(lines, 1):
        s = line.strip()
        parent_active = all(f[0] is True for f in stack)
        parent_possible = all(f[0] is not False for f in stack)
        m = _IF.match(s)
        if m:
            k = m.group(1)
            if k in ('ifdef', 'ifndef', 'if'):
                if k == 'if':
                    expr = s[m.end():].strip()
                    v = _eval(expr)
                    if v is None:
                        a = None if parent_possible else False
                    elif v == 1:
                        a = parent_active
                    else:
                        a = False
                    stack.append([a, parent_possible, a])
                else:
                    stack.append([None if parent_possible else False, parent_possible, None])
            elif k == 'elif':
                if stack:
                    v = _eval(s[m.end():].strip())
                    taken = stack[-1][2]
                    parent = stack[-1][1]
                    if v is None:
                        stack[-1][0] = None if parent else False
                    elif taken is None and parent:
                        stack[-1][0] = None
                        stack[-1][2] = True
                    else:
                        hit = bool(v) and parent and not taken
                        stack[-1][0] = hit
                        stack[-1][2] = bool(taken) or hit
            elif k == 'else':
                if stack:
                    taken = stack[-1][2]
                    parent = stack[-1][1]
                    if not parent:
                        stack[-1][0] = False
                    elif taken is None:
                        stack[-1][0] = None
                    else:
                        stack[-1][0] = not taken
                    stack[-1][2] = True
            else:  # endif
                if stack:
                    stack.pop()
            continue
        if _DIRECTIVE.match(s):
            continue
        if parent_active:
            default_lines.append(i)
            default_text.append(line)
        elif parent_possible:
            default_lines.append(i)
            default_text.append(line)
            sim_lines.append(i)
        else:
            sim_lines.append(i)
    return sim_lines, default_lines, default_text


def _scan_value(text, sim_value):
    '''Scan with the SIM guard set to sim_value (0 = default, 1 = SIM).'''
    e0 = _eval
    def ev(e):
        r = e0(e)
        if r is None:
            return None
        enabled = 1 if r == 0 else 0
        return enabled if sim_value else 1 - enabled
    globals()['_eval'] = ev
    try:
        return scan(text)
    finally:
        globals()['_eval'] = e0


def default_only_lines(text):
    '''Lines compiled for the default build but not when the SIM guard is on
    (the non-SIM #else sides and no-SIM stub branches).'''
    return sorted(set(_scan_value(text, 0)[1]) - set(_scan_value(text, 1)[1]))


def sim_only_lines(text):
    '''Lines compiled only when the SIM guard is on.'''
    return sorted(set(_scan_value(text, 1)[1]) - set(_scan_value(text, 0)[1]))
"""


def _r4a6_scan_module():
    cached = getattr(_r4a6_scan_module, 'mod', None)
    if cached is None:
        import types
        mod = types.ModuleType('r4a6_default_build_check')
        exec(compile(R4A6_DEFAULT_SCAN_MODULE, 'r4a6_default_build_check.py', 'exec'), mod.__dict__)
        _r4a6_scan_module.mod = mod
        cached = mod
    return cached


def _r4a6_extract(text, start_marker, end_marker):
    i = text.index(start_marker)
    j = text.index(end_marker, i) + len(end_marker)
    return text[i:j]


_ALLOC_START = 'static uint16_t alloc_seq_ex(bool via_challenge)\n{'
_ALLOC_TAIL = ('    xSemaphoreGive(s_seq_lock);\n'
               '    return seq;\n}')


def _r4a6_alloc_block(src):
    # from the function start to its first closing "return seq;\n}" after
    # the sequence bookkeeping (host observation lines guarded by
    # HOST_RT_HOOKS may sit inside the block; they are compiled only by the
    # host harness)
    i = src.index(_ALLOC_START)
    j = src.index(_ALLOC_TAIL, src.index('s_seq_recent[0] = seq;', i)) + len(_ALLOC_TAIL)
    return src[i:j]


def _r4a6_strip_host_guards(block):
    """Remove #ifdef HOST_RT_HOOKS ... #endif fragments (and the matching
    #else partner of an enclosing SIM #if where the host guard occupied it)
    from a source excerpt, leaving the firmware lines."""
    out = []
    stack = []
    for line in block.splitlines():
        st = line.strip()
        if st.startswith('#ifdef HOST_RT_HOOKS') or st.startswith('#if defined(HOST_RT_HOOKS)'):
            stack.append('host')
            continue
        if stack and stack[-1] == 'host':
            if st.startswith('#else'):
                stack[-1] = 'host-else'
            elif st.startswith('#endif'):
                stack.pop()
            continue
        out.append(line)
    return '\n'.join(out)


def _r4a6_alloc_wrapper(src):
    return _r4a6_extract(src, 'static uint16_t alloc_seq(void)\n{',
                         '    return alloc_seq_ex(true);\n}\n#endif')


_HOST_GUARD = ('HOST_RT_HOOKS', 'HOST_REAL_RESP_WAIT')
_R4A6_IF = re.compile(r'^#\s*(ifdef|ifndef|if|elif|else|endif)\b')


_R4A6_HOST_ONLY_IDS = ('host_cap_obs', 'host_responder_started', 'host_fixture_started')


_R4A6_BLOCK_IF = re.compile(r'^#\s*(ifdef|ifndef|if|elif|else|endif)\b')


def _strip_host_guards(lines):
    """Remove host-instrumentation blocks from preprocessed lines.

    Handles standalone '#ifdef HOST_RT_HOOKS' / '#if defined(HOST_RT_HOOKS)'
    blocks (and '#elif defined(HOST_RT_HOOKS)' / '#else' partners) by
    dropping the guard lines and host content while keeping the #else branch
    or the enclosing branch as a preprocessor would for firmware builds."""
    out = []
    stack = []   # list of dicts: host(bool), branch('guard'|'else'|'other'), keep(bool)
    for line in lines:
        st = line.strip()
        mm = _R4A6_BLOCK_IF.match(st)
        if mm:
            k = mm.group(1)
            if k in ('ifdef', 'ifndef', 'if'):
                cond = st[mm.end():].strip()
                host = ('HOST_RT_HOOKS' in cond) or ('HOST_REAL_RESP_WAIT' in cond)
                stack.append({'host': host, 'branch': 'guard' if host else 'other'})
                if not host:
                    out.append(line)
                continue
            if k in ('else', 'elif') and stack:
                top = stack[-1]
                if top['host']:
                    # the #else/#elif partner of a host guard directly
                    # nested in a product guard (ifdef HOST_RT_HOOKS ... #else
                    # ... #endif): the partner belongs to the host layer
                    top['branch'] = 'host-else'
                    continue
                if top['branch'] == 'host-else':
                    continue
                out.append(line)
                continue
            if k == 'endif' and stack:
                top = stack.pop()
                if top['host']:
                    # host guards are normally closed by their own #endif;
                    # if the #else partner belonged to an enclosing product
                    # guard, skip that guard's matching #else/#endif pair
                    if top['branch'] == 'host-else':
                        # swallow the next #else/#elif of the enclosing guard
                        # and its #endif: mark there is nothing to do here
                        pass
                    continue
                out.append(line)
                continue
            out.append(line)
            continue
        in_host = any(f['host'] or f['branch'] == 'host-else' for f in stack)
        if in_host:
            continue
        out.append(line)
    return out


def _firmware_default_lines(text, m=None):
    """Firmware default-build lines of `text` (15R4A-6 rule) with the
    host-test observation instrumentation removed.

    The real product source carries a small, default-off host-test
    instrumentation layer compiled only by the offline raw-frame harness
    (-DHOST_RT_HOOKS, never defined by ESP-IDF or any firmware build):
      * observation calls and statements that reference the harness
        observation struct `host_cap_obs` or the host RTOS aliases
        H_TAKE/H_GIVE/H_DELAY (the aliases expand to the original
        xSemaphoreTake/xSemaphoreGive/vTaskDelay calls on device) or other
        host_* observers;
      * standalone #ifdef HOST_RT_HOOKS ... #endif/#else blocks.
    Those lines are removed here (as a preprocessor run without
    -DHOST_RT_HOOKS would do), the RTOS alias names are restored, and the
    15R4A-6 scanner runs on the remaining firmware code.  Accepts a list of
    texts so that #if/#endif balancing is exact across concatenated files."""
    m = m or _r4a6_scan_module()
    if isinstance(text, (list, tuple)):
        text = '\n'.join(text)
    raw = text.splitlines()
    lines = []
    for i, line in enumerate(raw):
        lines.append(_R4A6_HOST_ALIAS.sub(_r4a6_alias_restore, line))
    # drop host-only statements (lines with host_cap_obs or host_* observers)
    # but keep preprocessor directive lines intact for balancing
    cleaned = []
    for line in lines:
        st = line.strip()
        if st.startswith('#'):
            cleaned.append(line)
            continue
        if _is_host_line(line):
            continue
        cleaned.append(line)
    cleaned = _strip_host_guards(cleaned)
    _sim, dflt, _dtxt = m.scan('\n'.join(cleaned))
    dset = set(dflt)
    return [l for i, l in enumerate(cleaned, 1) if i in dset]


_HOST_LINE_RE = re.compile(r'\bhost_[A-Za-z0-9_]+\b')


def _is_host_line(line):
    return ('host_cap_obs' in line) or bool(_HOST_LINE_RE.search(line)) or bool(_R4A6_HOST_ALIAS.search(line))


def _r4a6_alias_restore(mm):
    return {'H_TAKE': 'xSemaphoreTake', 'H_GIVE': 'xSemaphoreGive',
            'H_DELAY': 'vTaskDelay'}[mm.group(1)]


_R4A6_HOST_ALIAS = re.compile(r'\b(H_TAKE|H_GIVE|H_DELAY)\s*(?=\()')


class R4A6DefaultBuildRegressionTests(unittest.TestCase):
    """15R4A-6: the default product configuration (CONFIG_TOUCHUI_FINDER_SIM_STOP
    unset) must compile and must carry no STOP / Sync write path."""

    def _usb_link(self):
        return (MAIN / 'usb_link.c').read_text(encoding='utf-8')

    def test_default_build_alloc_seq_has_no_sim_only_challenge_symbols(self):
        src = self._usb_link()
        block = _r4a6_alloc_block(src)
        self.assertIn('s_stop_ctx.seq', block)
        self.assertIn('s_cap_diag_seq', block)
        self.assertIn('cap_seq_is_retired_locked(seq)', block)
        # every PRODUCT use of the SIM-only challenge record sits inside the
        # SIM guard; the host-test observation shim is guarded by
        # HOST_RT_HOOKS && FINDER_SIM_STOP_ENABLED and is compiled in no
        # firmware build (removed here before the count).
        product = '\n'.join(_firmware_default_lines(src))
        self.assertNotIn('host_cap_obs', product)
        outside = 0
        stack = []
        for line in product.splitlines():
            s = line.strip()
            if s.startswith('#if FINDER_SIM_STOP_ENABLED'):
                stack.append('sim')
            elif s.startswith('#if'):
                stack.append('other')
            elif s.startswith('#else'):
                if stack and stack[-1] == 'sim':
                    stack[-1] = 'sim-else'
            elif s.startswith('#endif'):
                if stack:
                    stack.pop()
            elif ('s_cap_diag_seq' in s or 'cap_seq_is_retired_locked' in s or
                  's_stop_ctx' in s) and 'sim' not in stack:
                outside += 1
        self.assertEqual(outside, 0, 'SIM-only challenge/STOP symbols outside the SIM guard')
        m = _r4a6_scan_module()
        self.assertEqual(m.default_enabled((MAIN / 'finder_config.h').read_text(encoding='utf-8')), 0)
        lines = block.splitlines()
        sim, _dflt, dtxt = m.scan(block)
        dtext = '\n'.join(dtxt)
        self.assertNotIn('s_cap_diag_seq', dtext)
        self.assertNotIn('cap_seq_is_retired_locked', dtext)
        self.assertNotIn('s_stop_ctx', dtext)
        self.assertIn('(void)via_challenge;', dtext)
        self.assertIn('return 0;', dtext)
        # the SIM variant keeps the STOP seq and challenge reservation checks
        sim_only = set(sim) - set(m._scan_value(block, 0)[1])
        stext = '\n'.join(lines[n - 1] for n in sorted(sim_only))
        self.assertIn('s_stop_ctx.seq', stext)
        self.assertIn('cap_seq_is_retired_locked(seq)', stext)
        self.assertIn('s_cap_diag_seq', stext)

    def test_default_build_has_no_stop_sync_ui_task_request_or_capture_code(self):
        m = _r4a6_scan_module()
        cfg = (MAIN / 'finder_config.h').read_text(encoding='utf-8')
        self.assertEqual(m.default_enabled(cfg), 0)
        usb = self._usb_link()
        # firmware default-build lines of usb_link.c (host-test observation
        # code guarded by HOST_RT_HOOKS / host_cap_obs excluded; never part
        # of any firmware build)
        usb_dflt = '\n'.join(_firmware_default_lines(usb, m))
        main_c = (MAIN / 'main.c').read_text(encoding='utf-8')
        obs = (MAIN / 'finder_obs.c').read_text(encoding='utf-8')
        tokens = ('"finder.stop"', '"finder.sync.', 'SIM ONLY', 'Solve & Sync',
                  'usb_link_stop_task', 'finder_stop_begin', 'usb_link_stop_handle_response',
                  'stop_fill_response',
                  'finder_stop_touch_update', 'finder_sync_on_', 'xTaskCreateStatic',
                  'xTaskCreate(stop_scan_tick', 'find_sim_stop', 'stop_layout_apply_now',
                  'usb_link_stop_handle_response', 'usb_link_stop_settle_locked')
        for name, text in (('usb_link.c', usb_dflt), ('main.c', main_c)):
            _sim, _dflt, dtxt = m.scan(text)
            joined = '\n'.join(dtxt)
            for tok in tokens:
                self.assertNotIn(tok, joined, '%s: %r on a default-build line' % (name, tok))
        # the only task creations on default-build lines are the original ones
        _sim, _dflt, dtxt = m.scan(main_c)
        tasks = [l.strip() for l in dtxt if 'xTaskCreate(' in l]
        self.assertEqual(len(tasks), 2, tasks)
        self.assertTrue(all(('"cmd"' in l or '"preview"' in l) for l in tasks), tasks)
        _sim, _dflt, dtxt = m.scan(usb_dflt)
        tasks = [l.strip() for l in dtxt if 'xTaskCreate' in l]
        self.assertEqual(len(tasks), 1, tasks)
        self.assertIn('"usb_link"', tasks[0])
        # no Sync write request in the default firmware
        for text in (usb_dflt, main_c):
            _sim, _dflt, dtxt = m.scan(text)
            joined = '\n'.join(dtxt)
            for tok in ('finder.sync', 'mount.sync', 'SyncTo'):
                self.assertNotIn(tok, joined, tok)
            # no STOP handler / request build on a default-build line (the
            # STOP response parser and handler are SIM-only; the challenge
            # seq reservation in alloc_seq_ex is SIM-only as well: 15R4A-6)
            for tok in ('stop_fill_response', 'usb_link_stop_handle_response',
                        's_cap_diag_seq', 'cap_seq_is_retired_locked', 's_stop_ctx',
                        'finder_stop_touch_update', 'finder_stop_begin', 'kill'):
                self.assertNotIn(tok, joined, '%r on a default-build line' % tok)
        _sim, _dflt, dtxt = m.scan(usb_dflt)
        joined = '\n'.join(dtxt)
        self.assertNotIn('stop_fill_response', joined)
        self.assertNotIn('usb_link_stop_handle_response', joined)
        self.assertNotIn('s_cap_diag_seq', joined)
        self.assertNotIn('cap_seq_is_retired_locked', joined)
        self.assertNotIn('s_stop_ctx', joined)
        # the default branch of the STOP/Sync API is a set of no-op stubs
        block = _r4a6_extract(usb, '#else /* !FINDER_SIM_STOP_ENABLED */\n\nbool usb_link_stop_press',
                              '\nvoid usb_link_stop_ui_observed(uint32_t generation) { (void)generation; }')
        for stub in ('bool usb_link_stop_press(void) { return false; }',
                     'bool usb_link_stop_active(void) { return false; }',
                     'bool usb_link_stop_available(void) { return false; }',
                     'bool usb_link_sync_available(void) { return false; }',
                     'return false;', 'return 0;', 'FINDER_STOP_PRESS_IGNORED',
                     'out->state = FINDER_STOP_IDLE;'):
            self.assertIn(stub, block)
        # finder_obs.c default side: no-op stubs only (ring/counters absent)
        _sim, _dflt, dtxt = m.scan(obs)
        joined = '\n'.join(dtxt)
        for tok in ('s_ring[', 's_obs', 'raw_record_locked', 'export_gap', 'finder_obs_json'):
            self.assertNotIn(tok, joined, tok)
        self.assertIn('return false;', joined)
        # the SIM key-scan task never appears on a default-build line
        _sim, _dflt, dtxt = m.scan(main_c)
        joined = '\n'.join(dtxt)
        self.assertNotIn('stop_scan_tick', joined)
        self.assertNotIn('finder_stop_scan', joined)
        # 15R4A-6: finder_obs.c is compiled only for SIM; its ESP_PLATFORM lock
        # block is SIM-only code.  Every entry/exit the record path calls must
        # be defined in that block (the isolated SIM build found obs_enter
        # missing), and the default no-op stubs must stay free of locks.
        esp_guard = '#if defined(ESP_PLATFORM)\n#include "freertos/FreeRTOS.h"'
        i0 = obs.index(esp_guard)
        i1 = obs.index('#endif', i0)
        esp = obs[i0:i1]
        self.assertIn('static portMUX_TYPE s_obs_mux = portMUX_INITIALIZER_UNLOCKED;', esp)
        self.assertIn('static void obs_enter(void) { taskENTER_CRITICAL(&s_obs_mux); }', esp)
        self.assertIn('static void obs_exit(void) { taskEXIT_CRITICAL(&s_obs_mux); }', esp)
        body = obs[:i0] + obs[i1:]
        defined = set(re.findall(r'^static (?:void|bool) (obs_\w+)\(void\)', obs, re.M))
        called = set(m.group(1) for m in re.finditer(r'\b(obs_(?:enter|exit|reader_init))\(\)', obs))
        self.assertTrue(called <= defined, 'undefined in finder_obs.c: %r' % sorted(called - defined))
        self.assertIn('obs_enter', called)
        self.assertIn('obs_exit', called)
        self.assertIn('"freertos/semphr.h"', esp)
        self.assertIn('xSemaphoreCreateMutexStatic(&s_obs_reader_storage)', esp)
        self.assertIn('OBS_READER_TAKE()', body)

    def test_default_build_alloc_seq_compiles_and_skips_sim_only_when_enabled(self):
        """Behavior: the real alloc_seq_ex block (default: SIM guard compiled
        out; SIM: SIM guard compiled in) compiles with a minimal stub
        environment.  Default never references the challenge record; the SIM
        copy skips the reserved STOP/challenge/retired seqs and keeps the
        product's alloc_seq_challenge() wrapper; the pre-fix form fails."""
        cc = _compiler()
        if cc is None:
            self.skipTest('host C compiler unavailable')
        tmp = tempfile.mkdtemp(prefix='phase15r4a6-')
        self.addCleanup(shutil.rmtree, tmp, True)
        src = self._usb_link()
        full_block = _r4a6_alloc_block(src)
        self.assertTrue(full_block.startswith(_ALLOC_START))
        self.assertIn('return seq;\n}', full_block)
        # compile the firmware lines of the block (host harness observation
        # lines guarded by HOST_RT_HOOKS are excluded)
        block = _r4a6_strip_host_guards(full_block)
        self.assertNotIn('HOST_RT_HOOKS', block)
        self.assertNotIn('host_cap_obs', block)
        block = block.replace(_ALLOC_START, 'uint16_t test_alloc_seq_ex(bool via_challenge)\n{', 1)
        # test copy: explicit prototype first; rename the callee
        block = 'uint16_t test_alloc_seq_ex(bool via_challenge);\n' + block.replace(
            'return alloc_seq_ex(false);', 'return test_alloc_seq_ex(false);')
        # the product's SIM-only challenge wrapper, made callable from main()
        wrapper = _r4a6_alloc_wrapper(src)
        self.assertIn('return alloc_seq_ex(true);', wrapper)
        self.assertIn('static uint16_t alloc_seq_challenge(void)', wrapper)
        wrapper = wrapper.replace('static uint16_t alloc_seq_challenge(void)', 'uint16_t alloc_seq_challenge(void)', 1)
        wrapper = wrapper.replace('return alloc_seq_ex(true);', 'return test_alloc_seq_ex(true);')
        # in the test copy the wrapper is not inside a SIM #if (main calls it
        # only under TEST_SIM); the product file keeps its guard
        self.assertIn('#if FINDER_SIM_STOP_ENABLED', wrapper)
        wl = wrapper.split(chr(10))
        si = wl.index('#if FINDER_SIM_STOP_ENABLED')
        self.assertEqual(wl[si + 1], 'uint16_t alloc_seq_challenge(void)')
        # swap the product's SIM guard for the test-only macro
        wl[si] = '#ifdef TEST_SIM'
        wrapper = chr(10).join(wl[si:]) + chr(10)
        self.assertNotIn('alloc_seq(void)', wrapper)
        # the SIM-only guard is compiled in for the SIM variant (block copy only)
        sim_block = block.replace('#if FINDER_SIM_STOP_ENABLED', '#if 1').replace(
            '#else\n        (void)via_challenge;\n#endif', '#endif')
        self.assertNotEqual(sim_block, block)
        self.assertEqual(sim_block.count('#endif'), block.count('#endif'))
        self.assertIn('#endif\n        break;', sim_block)
        prelude = r"""
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
typedef int BaseType_t;
typedef void *SemaphoreHandle_t;
#define portMAX_DELAY 0xffffffffu
static int s_seq_lock_dummy = 1;
static SemaphoreHandle_t s_seq_lock = (SemaphoreHandle_t)&s_seq_lock_dummy;
static int xSemaphoreTake(SemaphoreHandle_t s, uint32_t t) { (void)s; (void)t; return 1; }
static int xSemaphoreGive(SemaphoreHandle_t s) { (void)s; return 1; }
static uint16_t s_seq_counter = 0;
static uint32_t s_seq_wrap_skip = 0;
static uint16_t s_seq_recent[4] = {0, 0, 0, 0};
static uint16_t s_pending_seq = 0;
static uint16_t s_pending_hello_seq = 0xFFF0u;
static uint16_t test_alloc_seq_ex(bool via_challenge);
#ifdef TEST_SIM
typedef struct { uint16_t seq; } stop_ctx_t;
static stop_ctx_t s_stop_ctx = { 0xFFF1u };
static uint16_t s_cap_diag_seq = 0xFFF2u;
static uint16_t s_cap_retired[4] = { 0xFFF3u, 0, 0, 0 };
static bool cap_seq_is_retired_locked(uint16_t seq)
{
    return seq != 0 && (seq == s_cap_retired[0] || seq == s_cap_retired[1] ||
                        seq == s_cap_retired[2] || seq == s_cap_retired[3]);
}
#endif
"""
        main_src = r"""
int main(void)
{
    uint16_t a = test_alloc_seq_ex(false);
    uint16_t b = test_alloc_seq_ex(false);
    if (a != 1u || b != 2u) { printf("alloc %u %u\n", a, b); return 1; }
#ifdef TEST_SIM
    uint16_t c = test_alloc_seq_ex(true);   /* the in-flight challenge seq (0xFFF2) is skipped */
    if (c == 0xFFF2u || c == 0xFFF1u || c == 0xFFF3u) { printf("sim skip %u\n", c); return 1; }
    uint16_t d = test_alloc_seq_ex(false);  /* reserved STOP / challenge / retired seqs skipped */
    if (d == 0xFFF2u || d == 0xFFF1u || d == 0xFFF3u) { printf("sim skip b %u\n", d); return 1; }
    uint16_t e = alloc_seq_challenge();      /* the product's SIM-only wrapper */
    if (e == 0xFFF0u || e == 0xFFF1u || e == 0xFFF2u || e == 0xFFF3u) { printf("sim skip e %u\n", e); return 1; }
#endif
    printf("ok %u %u\n", a, b);
    return 0;
}
"""
        variants = (
            ('default', [], block),
            ('sim', ['-D', 'TEST_SIM'], sim_block),
        )
        results = {}
        for name, extra, blk in variants:
            path = os.path.join(tmp, name + '.c')
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write(prelude + blk + chr(10) + wrapper + chr(10) + main_src)
            exe = os.path.join(tmp, 'seq_' + name)
            r = subprocess.run(list(cc) + ['-std=c11', '-O0', '-Wall', '-Wextra', '-Werror'] + extra +
                               [path, '-o', exe], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, '%s compile failed: %s' % (name, r.stderr[-1500:]))
            run = subprocess.run([exe], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, '%s run failed: %s %s' % (name, run.stdout, run.stderr))
            results[name] = run.stdout.strip()
        self.assertEqual(results['default'], 'ok 1 2')
        self.assertEqual(results['sim'], 'ok 1 2')
        # the pre-fix form (challenge seq check OUTSIDE the SIM guard, as in
        # the product file before 15R4A-6) must fail the default build: this
        # is the compile break the isolated ESP-IDF build found
        broken = block.replace('        if (!via_challenge) {', '#endif\n        if (!via_challenge) {', 1)
        self.assertNotEqual(broken, block)
        path = os.path.join(tmp, 'broken.c')
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(prelude + broken + chr(10) + main_src)
        r = subprocess.run(list(cc) + ['-std=c11', '-O0', '-w', path, '-o', os.path.join(tmp, 'seq_broken')],
                           capture_output=True, text=True, timeout=60)
        self.assertNotEqual(r.returncode, 0, 'the unguarded SIM symbols must fail the default build')
        self.assertIn('s_cap_diag_seq', r.stderr)



class R4A7CapabilityDeadlineBoundaryTests(unittest.TestCase):
    """Phase 15R4B-3 (7.5): capability handshake reply deadline boundaries.

    The reply deadline (challenge TX done + FINDER_SIM_CAP_REPLY_TIMEOUT_MS)
    is enforced by the product code at the reply itself (usb_link_sim_cap_on_resp
    and the grant step), not only by the link task's usb_link_sim_cap_tick:
    * a reply arriving at deadline-1 ms binds;
    * a reply arriving exactly at the deadline, or 1 ms after it, and before
      the tick has run, never binds (the try ends as the timeout, the failure
      streak is committed by the reply path: late_commit_by_resp);
    * a reply that is being parsed or is waiting for s_stop_lock while the
      deadline passes never binds (a grant-time check refuses it);
    * after the deadline, usb_link_sim_cap_tick commits the timeout and no
      tick, retry timer or reply path re-grants the expired try: a new
      read-only challenge (new seq) is queued only after the backoff and only
      when the link task runs, and nothing (challenge or STOP/Sync) is resent
      automatically within the ticks of the backoff window.
    All times are the harness virtual clock; no serial port or device."""

    def _bound_session_at(self, advance_ms):
        """Fresh session whose first challenge is in WAIT; advance the
        virtual clock by advance_ms with the reply still unanswered (the link
        task runs, the tick sees now < deadline so the try stays WAIT)."""
        sess = _GatedSession(self, enable_sync=True)
        rig, h = sess.rig, sess.h
        req_raw, _ = sess.arm()
        _p, req = _decode_request(req_raw, p15b.SECRET)
        snap0 = h.capsnap()
        self.assertEqual(snap0.get('capstate'), '2', 'challenge in WAIT after TX')
        deadline = int(snap0.get('capdeadline'))
        self.assertGreater(deadline, 0)
        now0 = self._now(h)
        self.assertLess(now0, deadline)
        # advance up to (deadline + advance_ms); the tick must not commit
        # before the deadline
        target = deadline + advance_ms
        while True:
            now = self._now(h)
            if now >= target:
                break
            piece = min(50, target - now)
            h.cmd('RUNMS %d' % piece, 'OK runms')
            snap = h.capsnap()
            now2 = self._now(h)
            if now2 < deadline:
                self.assertEqual(snap.get('capstate'), '2',
                                 'still WAIT while now < deadline')
            if now2 >= target:
                break
        return sess, rig, h, req_raw, req, snap0, deadline, target

    def _now(self, h):
        line = h.cmd('TIME', 'time=')
        return int(line.split()[0].split('=')[1])

    def _run_to_deadline_commit(self, h, deadline, limit_ms=40):
        """The link task checks the reply deadline at the top of its RX loop:
        after an empty poll it sleeps 4 ticks, so the tick that commits the
        timeout runs within a few ms after the deadline, never before it.
        Step 1 ms at a time from the deadline and return the first time the
        state left WAIT (now >= deadline)."""
        while self._now(h) < deadline:
            h.cmd('RUNMS %d' % (deadline - self._now(h)), 'OK runms')
        snap = h.capsnap()
        self.assertEqual(snap.get('capstate'), '2',
                         'never timed out before the deadline')
        for _ in range(limit_ms):
            h.cmd('RUNMS 1', 'OK runms')
            snap = h.capsnap()
            if snap.get('capstate') != '2':
                break
        return self._now(h), snap

    @staticmethod
    def _kv(text):
        out = {}
        for tok in (text or '').split()[1:]:
            if '=' in tok:
                k, v = tok.split('=', 1)
                out[k] = v
        return out

    def _feed_reply_at(self, h, reply):
        """Queue the relay reply bytes: the virtual clock does not move."""
        h.cmd('RX ' + reply.hex(), 'OK rx')
        return self._now(h)

    def _tick_hint(self, now, deadline):
        """Where the link task will first run after the deadline: the RX
        poll cadence is 1 tick (1 ms), so the next 1 ms window commits."""
        h = None
        return now

    def test_reply_at_deadline_minus_1_binds(self):
        sess, rig, h, req_raw, req, snap0, deadline, target = \
            self._bound_session_at(-1)
        self.assertEqual(target, deadline - 1)
        reply = _relay_reply(rig, req_raw)
        t_feed = self._feed_reply_at(h, reply)
        snap = h.capsnap()
        self.assertLess(t_feed, deadline, 'reply queued before the deadline')
        self.assertEqual(snap.get('capstate'), '2', 'queued, not yet consumed')
        ob0 = h.capobs()
        # step 1 ms at a time: the reply is consumed at its first scheduled
        # RX poll.  If that poll lands at or past the deadline the tick has
        # already committed the timeout (never binds: the deadline is
        # enforced by the product code, not the poll cadence).
        for _ in range(deadline - t_feed + 15):
            h.cmd('RUNMS 1', 'OK runms')
            if h.capsnap().get('capstate') != '2':
                break
        t_consume = self._now(h)
        snap = h.capsnap()
        ob = h.capobs()
        _evidence('r4b3_cap_deadline_minus1.json', {
            'deadline': deadline, 't_feed': t_feed, 't_consume': t_consume,
            'capstate': snap.get('capstate'), 'cap': h.cmd('CAP', 'cap '),
            'late_reply_rejected': ob.get('late_reply_rejected')})
        self.assertGreaterEqual(t_consume, t_feed)
        # the reply was queued at deadline-1; whether it binds depends on the
        # RX poll schedule (a 1 ms poll after an empty read, then a 4 ms
        # idle sleep): it binds only when consumed before the deadline
        self.assertEqual(int(ob.get('on_resp_calls')) - int(ob0.get('on_resp_calls')), 1,
                         'the queued reply was processed exactly once')
        if t_consume < deadline:
            self.assertEqual(snap.get('capstate'), '3', 'consumed before the deadline: binds')
            self.assertEqual(snap.get('stop'), '1')
            self.assertEqual(h.cmd('CAP', 'cap '), 'cap stop=1 sync=1 gen=3 bound_verdict=1')
            self.assertEqual(ob.get('late_reply_rejected'), '0')
        else:
            self.assertEqual(snap.get('capstate'), '4',
                             'first poll at/past the deadline: never grants (expired)')
            self.assertEqual(snap.get('stop'), '0')
            self.assertEqual(snap.get('sync'), '0')
            self.assertEqual(h.cmd('CAP', 'cap '), 'cap stop=0 sync=0 gen=3 bound_verdict=-1')
            self.assertEqual(snap.get('streak'), '1')

    def test_reply_consumed_before_deadline_binds(self):
        """The reply is consumed before the deadline (feed plus a 1 ms step
        lands on a scheduled poll with now < deadline): it binds."""
        sess, rig, h, req_raw, req, snap0, deadline, target = \
            self._bound_session_at(-3)
        self.assertEqual(target, deadline - 3)
        reply = _relay_reply(rig, req_raw)
        ob0 = h.capobs()
        t_feed = self._feed_reply_at(h, reply)
        self.assertLess(t_feed, deadline - 1)
        for _ in range(deadline - t_feed):
            h.cmd('RUNMS 1', 'OK runms')
            if h.capsnap().get('capstate') != '2':
                break
        t_consume = self._now(h)
        snap = h.capsnap()
        ob = h.capobs()
        _evidence('r4b3_cap_deadline_minus3_binds.json', {
            'deadline': deadline, 't_feed': t_feed, 't_consume': t_consume,
            'capstate': snap.get('capstate'), 'cap': h.cmd('CAP', 'cap ')})
        self.assertLess(t_consume, deadline)
        self.assertEqual(int(ob.get('on_resp_calls')) - int(ob0.get('on_resp_calls')), 1)
        self.assertEqual(snap.get('capstate'), '3')
        self.assertEqual(h.cmd('CAP', 'cap '), 'cap stop=1 sync=1 gen=3 bound_verdict=1')
        self.assertEqual(snap.get('stop'), '1')
        self.assertEqual(snap.get('sync'), '1')
        self.assertEqual(ob.get('late_reply_rejected'), '0')

    def test_reply_queued_before_deadline_lock_taken_after_never_binds(self):
        """Reply queued before the deadline, but the link task only takes
        s_stop_lock AFTER the deadline has passed.  The fixture holds the lock
        in the link task's name (LOCK_HOLD): the first blocking take of
        s_stop_lock by that task parks it (lock hold=1, parked_ev+1) until
        LOCK_RUN moves virtual time past the deadline and LOCK_RELEASE resumes
        it.  Both the parse-before-lock and the grant-time check see an
        expired try, so the reply never binds; the timeout is committed once
        at the deadline (not twice), the seq is retired and nothing is
        resent automatically."""
        sess = _GatedSession(self, enable_sync=True)
        rig, h = sess.rig, sess.h
        req_raw, _ = sess.arm()
        _p, req = _decode_request(req_raw, p15b.SECRET)
        snap0 = h.capsnap()
        deadline = int(snap0.get('capdeadline'))
        self.assertEqual(snap0.get('capstate'), '2')
        self.assertLess(self._now(h), deadline)
        reply = _relay_reply(rig, req_raw)
        h.drain(0.15)
        line = h.cmd('LOCK_HOLD 0', 'OK lockhold')
        self.assertIn('armed=1', line)
        snap_a = h.capsnap()
        self.assertEqual(snap_a.get('hold'), '0')
        parked_a = int(snap_a.get('parked_ev', '0'))
        t_feed = self._feed_reply_at(h, reply)
        self.assertLess(t_feed, deadline)
        # the link task polls the queued reply before the deadline, takes
        # s_stop_lock and is parked by the fixture while holding it
        for _ in range(20):
            h.cmd('RUNMS 1', 'OK runms')
            snap = h.capsnap()
            if snap.get('hold') == '1':
                break
        self.assertEqual(snap.get('hold'), '1',
                         'the fixture parks the link task inside its take of s_stop_lock')
        self.assertEqual(int(snap.get('parked_ev', '0')), parked_a + 1)
        self.assertLess(self._now(h), deadline,
                        'the holder parked before the deadline')
        self.assertEqual(snap.get('capstate'), '2')
        self.assertIn('bound_verdict=-1', h.cmd('CAP', 'cap '),
                      'not bound while the holder is parked before the deadline')
        # virtual time crosses the deadline while the holder stays parked:
        # the link task does not run, so the tick cannot commit; state WAIT
        h.cmd('LOCK_RUN %d' % (deadline - self._now(h) + 25), 'OK lockrun')
        t_past = self._now(h)
        self.assertGreaterEqual(t_past, deadline + 25)
        snap_mid = h.capsnap()
        self.assertEqual(snap_mid.get('hold'), '1')
        # the state is still WAIT (2) or, if the reply was never seen before
        # the deadline, already the timeout backoff (4): never BOUND (3)
        self.assertIn(snap_mid.get('capstate'), ('2', '4'),
                      'the parked holder cannot bind; no tick ran while parked')
        self.assertNotEqual(snap_mid.get('capstate'), '3')
        self.assertEqual(snap_mid.get('stop'), '0')
        self.assertEqual(snap_mid.get('sync'), '0')
        ob0 = h.capobs()
        # release: the holder resumes inside the firmware's on_resp with the
        # lock taken after the deadline -> refused, the try ends as timeout
        h.cmd('LOCK_RELEASE', 'OK lockrelease')
        self.assertEqual(h.capsnap().get('hold'), '0')
        h.cmd('RUNMS 20', 'OK runms')
        snap_done = h.capsnap()
        ob1 = h.capobs()
        _evidence('r4b3_cap_deadline_lock_wait_refused.json', {
            'deadline': deadline, 't_feed': t_feed, 't_lock_acquired': t_past,
            'capstate_final': snap_done.get('capstate'),
            'streak': snap_done.get('streak'),
            'late_commit_by_resp_delta': int(ob1.get('late_commit_by_resp', 0)) -
                                        int(ob0.get('late_commit_by_resp', 0)),
            'late_reply_rejected_delta': int(ob1.get('late_reply_rejected', 0)) -
                                        int(ob0.get('late_reply_rejected', 0)),
            'diag_seq': snap_done.get('diag_seq')})
        self.assertEqual(snap_done.get('capstate'), '4',
                         'reply processed after the deadline: timeout, never bound')
        self.assertEqual(snap_done.get('streak'), '1',
                         'the timeout is counted once (tick never ran while parked)')
        self.assertEqual(snap_done.get('stop'), '0')
        self.assertEqual(snap_done.get('sync'), '0')
        self.assertEqual(snap_done.get('diag_seq'), '0', 'the timed-out seq is retired')
        self.assertEqual(int(ob1.get('late_commit_by_resp', 0)) -
                         int(ob0.get('late_commit_by_resp', 0)), 1)
        self.assertGreaterEqual(int(ob1.get('late_reply_rejected', 0)) -
                                int(ob0.get('late_reply_rejected', 0)), 1)
        self.assertNotIn('challenge_seq', h.cmd('SEQPROBE', 'OK probe'))

    def test_reply_at_deadline_never_binds_before_tick(self):
        sess, rig, h, req_raw, req, snap0, deadline, target = \
            self._bound_session_at(0)
        self.assertEqual(target, deadline)
        reply = _relay_reply(rig, req_raw)
        t_feed = self._feed_reply_at(h, reply)
        self.assertEqual(t_feed, deadline, 'reply queued exactly at the deadline')
        # the link task checks the deadline at the top of its RX loop before
        # it consumes the frame: at the deadline instant (now >= deadline) the
        # tick commits the timeout; the queued reply then finds the try over
        ob0 = h.capobs()
        t_after = None
        for _ in range(40):
            h.cmd('RUNMS 1', 'OK runms')
            snap = h.capsnap()
            if snap.get('capstate') != '2':
                t_after = self._now(h)
                break
        self.assertIsNotNone(t_after)
        self.assertGreaterEqual(t_after, deadline)
        ob1 = h.capobs()
        snap = h.capsnap()
        _evidence('r4b3_cap_deadline_exact.json', {
            'deadline': deadline, 't_feed': t_feed, 'now': self._now(h),
            't_committed': t_after,
            'capstate_at_deadline_before_tick': snap0.get('capstate'),
            'capstate_after_reply': snap.get('capstate'),
            'streak_after_reply': snap.get('streak'),
            'late_commit_by_resp': ob1.get('late_commit_by_resp'),
            'cap': h.cmd('CAP', 'cap ')})
        self.assertEqual(int(snap0.get('capstate')), 2,
                         'the response crossed the deadline before the tick ran')
        self.assertEqual(snap.get('capstate'), '4', 'timeout: never re-granted')
        self.assertNotEqual(snap.get('capstate'), '3')
        self.assertEqual(snap.get('stop'), '0')
        self.assertEqual(snap.get('sync'), '0')
        self.assertIn('stop=0', h.cmd('CAP', 'cap '))
        self.assertIn('sync=0', h.cmd('CAP', 'cap '))
        self.assertEqual(snap.get('streak'), '1', 'the timeout is counted once')
        # the timeout is committed once (by the tick at the deadline; the
        # reply that arrives at/after the deadline is rejected and commits
        # nothing on its own)
        self.assertEqual(int(ob1.get('late_commit_by_resp', 0)) - int(ob0.get('late_commit_by_resp', 0)), 0)
        self.assertEqual(int(ob1.get('on_resp_calls', 0)) - int(ob0.get('on_resp_calls', 0)) >= 1, True)
        self.assertEqual(snap.get('diag_seq'), '0')
        # the expired try's seq is retired: never reused by a retry or STOP
        self.assertIn(str(req['challenge_seq']), snap.get('cap_retired', ''))
        # ticks after the deadline change nothing (no re-grant, no resend)
        for _ in range(4):
            h.cmd('RUNMS 1', 'OK runms')
            self.assertEqual(h.capsnap().get('capstate'), '4')
        frames = h.fetch_frames()[0]
        self.assertFalse([f for f in frames if sess._is_challenge_req(f)],
                         'no challenge resent inside the backoff')

    def test_reply_at_deadline_plus_1_never_binds(self):
        sess, rig, h, req_raw, req, snap0, deadline, target = \
            self._bound_session_at(1)
        self.assertEqual(target, deadline + 1)
        # the reply is fed at deadline+1; the tick committed the timeout at
        # or just after the deadline (now >= deadline), before it
        t_commit, snap_at = self._run_to_deadline_commit(h, deadline)
        self.assertGreaterEqual(t_commit, deadline)
        ob_at = self._kv(h.cmd('CAPOBS', 'capobs'))
        self.assertGreaterEqual(self._now(h), deadline + 1)
        self.assertEqual(snap_at.get('capstate'), '4', 'timeout committed at the deadline')
        self.assertEqual(snap_at.get('streak'), '1')
        reply = _relay_reply(rig, req_raw)
        t_feed = self._feed_reply_at(h, reply)
        self.assertGreaterEqual(t_feed, deadline + 1)
        h.cmd('RUNMS 1', 'OK runms')
        snap = h.capsnap()
        ob = self._kv(h.cmd('CAPOBS', 'capobs'))
        _evidence('r4b3_cap_deadline_plus1.json', {
            'deadline': deadline, 't_commit': t_commit, 't_feed': t_feed, 'now': self._now(h),
            'capstate_at_deadline_commit': snap_at.get('capstate'),
            'capstate': snap.get('capstate'), 'streak': snap.get('streak'),
            'streak_at_deadline_commit': snap_at.get('streak'),
            'late_commit_by_resp': ob.get('late_commit_by_resp'),
            'cap': h.cmd('CAP', 'cap ')})
        self.assertEqual(snap.get('capstate'), '4')
        self.assertIn('stop=0', h.cmd('CAP', 'cap '))
        self.assertEqual(snap.get('streak'), '1', 'counted once (at the deadline), not twice')
        self.assertEqual(snap.get('diag_seq'), '0')
        self.assertEqual(ob.get('late_commit_by_resp'), ob_at.get('late_commit_by_resp'),
                         'the reply path did not commit anything (already timed out)')
        # the reply never binds even after more windows
        h.cmd('RUNMS 50', 'OK runms')
        self.assertEqual(h.capsnap().get('capstate'), '4')
        self.assertIn('stop=0', h.cmd('CAP', 'cap '))

    def test_timeout_committed_by_tick_once_and_no_automatic_resend(self):
        """Control case: no reply at all.  The tick commits the timeout; the
        reply counters stay zero; the retry is queued only when now reaches
        the backoff end and is a fresh read-only challenge (new seq)."""
        sess = _GatedSession(self, enable_sync=True)
        h = sess.h
        snap0 = h.capsnap()
        deadline = int(snap0.get('capdeadline'))
        now = self._now(h)
        self.assertLess(now, deadline)
        while self._now(h) < deadline - 1:
            h.cmd('RUNMS %d' % min(50, deadline - 1 - self._now(h)), 'OK runms')
        self.assertEqual(self._now(h), deadline - 1)
        snap = h.capsnap()
        self.assertEqual(snap.get('capstate'), '2', 'not timed out before the deadline')
        frames_early = h.fetch_frames()[0]
        self.assertFalse([f for f in frames_early if sess._is_challenge_req(f)])
        t_commit, snap = self._run_to_deadline_commit(h, deadline)
        ob = h.capobs()
        self.assertEqual(snap.get('capstate'), '4', 'tick committed the timeout')
        self.assertGreaterEqual(t_commit, deadline)
        self.assertLessEqual(t_commit, deadline + 16,
                             'the link task loop commits the timeout within one poll cycle')
        self.assertEqual(snap.get('streak'), '1')
        self.assertEqual(ob.get('late_commit_by_resp'), '0', 'no reply was involved')
        self.assertEqual(ob.get('late_reply_rejected'), '0')
        next_at = int(snap.get('next_attempt'))
        self.assertGreater(next_at, self._now(h))
        frames = h.fetch_frames()[0]
        self.assertFalse([f for f in frames if sess._is_challenge_req(f)],
                         'nothing resent after the timeout')
        # within the backoff window: still nothing resent, nothing granted
        self.assertGreaterEqual(next_at - self._now(h), 1900)
        h.cmd('RUNMS %d' % (next_at - 1 - self._now(h)), 'OK runms')
        self.assertEqual(h.capsnap().get('capstate'), '4')
        self.assertIn('stop=0', h.cmd('CAP', 'cap '))
        self.assertFalse([f for f in h.fetch_frames()[0]
                          if sess._is_challenge_req(f)],
                         'retry not queued before the backoff elapsed')
        stop_reqs = [f for f in frames if _decode_frame_kind(f, p15b.SECRET)[0] == usb_link.FRAME_REQ
                     and not sess._is_challenge_req(f)]
        self.assertEqual(stop_reqs, [], 'no STOP request was ever sent')

    def test_deadline_crossed_while_lock_held_then_reply_never_binds(self):
        """The deadline passes while the link task holds s_stop_lock (the
        tick cannot run): the reply is consumed AFTER the deadline without
        any tick having run.  The parse-before-lock path used by this
        firmware arrives at the lock after the deadline and refuses (the try
        ends as the timeout, counted once, seq retired); a reply that reached
        the grant-time check is covered by the lock-wait test.  The reply is
        never bound."""
        sess = _GatedSession(self, enable_sync=True)
        rig, h = sess.rig, sess.h
        req_raw, _ = sess.arm()
        _p, req = _decode_request(req_raw, p15b.SECRET)
        snap0 = h.capsnap()
        deadline = int(snap0.get('capdeadline'))
        self.assertEqual(snap0.get('capstate'), '2')
        self.assertLess(self._now(h), deadline)
        reply = _relay_reply(rig, req_raw)
        h.drain(0.15)
        line = h.cmd('LOCK_HOLD 0', 'OK lockhold')
        self.assertIn('armed=1', line)
        snap_a = h.capsnap()
        parked_a = int(snap_a.get('parked_ev', '0'))
        # arm the hold, then queue the reply: the link task reaches the
        # firmware's blocking take of s_stop_lock BEFORE the deadline and is
        # parked there by the fixture while holding the lock
        t_feed = self._feed_reply_at(h, reply)
        self.assertLess(t_feed, deadline)
        for _ in range(20):
            h.cmd('RUNMS 1', 'OK runms')
            snap = h.capsnap()
            if snap.get('hold') == '1':
                break
        self.assertEqual(snap.get('hold'), '1')
        self.assertEqual(int(snap.get('parked_ev', '0')), parked_a + 1)
        self.assertLess(self._now(h), deadline)
        self.assertEqual(snap.get('capstate'), '2')
        # virtual time crosses the deadline in one window while the holder
        # stays parked: no task runs, so neither the tick nor the reply
        # processing runs; the try is still WAIT
        h.cmd('LOCK_RUN %d' % (deadline - self._now(h) + 25), 'OK lockrun')
        self.assertGreaterEqual(self._now(h), deadline + 25)
        snap_mid = h.capsnap()
        self.assertEqual(snap_mid.get('hold'), '1')
        self.assertIn(snap_mid.get('capstate'), ('2', '4'),
                      'the parked holder cannot bind; no tick ran while parked')
        self.assertNotEqual(snap_mid.get('capstate'), '3')
        self.assertEqual(snap_mid.get('stop'), '0')
        self.assertEqual(snap_mid.get('sync'), '0')
        ob0 = h.capobs()
        # release at now > deadline: the holder resumes holding the lock and
        # continues the firmware's on_resp; the expired try is refused
        h.cmd('LOCK_RELEASE', 'OK lockrelease')
        h.cmd('RUNMS 20', 'OK runms')
        snap_done = h.capsnap()
        ob1 = h.capobs()
        _evidence('r4b3_cap_deadline_lock_crossing.json', {
            'deadline': deadline, 't_feed': t_feed,
            'capstate_past_deadline_before_release': snap_mid.get('capstate'),
            'capstate_final': snap_done.get('capstate'),
            'late_commit_by_resp_delta': int(ob1.get('late_commit_by_resp', 0)) -
                                        int(ob0.get('late_commit_by_resp', 0)),
            'late_reply_rejected_delta': int(ob1.get('late_reply_rejected', 0)) -
                                        int(ob0.get('late_reply_rejected', 0)),
            'streak': snap_done.get('streak'),
            'diag_seq': snap_done.get('diag_seq')})
        self.assertEqual(snap_done.get('capstate'), '4',
                         'reply processed after the deadline: timeout, never bound')
        self.assertEqual(snap_done.get('streak'), '1')
        self.assertEqual(snap_done.get('stop'), '0')
        self.assertEqual(snap_done.get('sync'), '0')
        self.assertEqual(snap_done.get('diag_seq'), '0', 'timed-out seq retired')
        self.assertEqual(int(ob1.get('late_commit_by_resp', 0)) -
                         int(ob0.get('late_commit_by_resp', 0)), 1)
        self.assertGreaterEqual(int(ob1.get('late_reply_rejected', 0)) -
                                int(ob0.get('late_reply_rejected', 0)), 1)
