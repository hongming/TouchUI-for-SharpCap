/* TouchUI Phase 15R4A-0 — raw-frame round-trip host harness (L1 offline).
 *
 * Compiles the REAL firmware/main/usb_link.c: the build copies the current
 * product source into the build directory as usb_link.c and this file
 * includes it.  The host hooks live in the product file under
 * #ifdef HOST_RT_HOOKS (off by default; never in a firmware build).
 * Only hardware endpoints are replaced: TinyUSB CDC (in-memory RX byte
 * queue + captured TX bytes), FreeRTOS (polled single-thread task and
 * semaphore model with a virtual clock), NVS (in-memory secret), timers,
 * RNG, mbedtls HMAC/SHA-256 primitives and cjson->strdup (HOST_GUARD only).
 * COBS, CRC32, HMAC tag placement, cJSON, HELLO, the signed capability
 * challenge, response dispatch and the STOP state machine are firmware code.
 * Never flashed; no serial port, NVS or real device is opened.
 *
 * stdout line protocol (all byte output is hex, kept in memory by tests):
 *   TX <stream> <type> <seq> <flags> <len> <hex>   firmware -> CDC write
 *   _TXDONE <gen> <avail> <active> <state> <sent|nosend> <reason>
 *   _CHK <key> <gen> <avail> <active> <state>
 *   OK ... / press=N / status ... / ctx ... / cap ... / obs json=...
 */
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <pthread.h>
#include <errno.h>
#include "esp_err.h"
#include "finder_obs.h"
#include "freertos/FreeRTOS.h"
#include "esp_timer.h"
#include "esp_heap_caps.h"
#include "esp_random.h"
#include "mbedtls/md.h"
#include "mbedtls/sha256.h"
#include "tinyusb_cdc_acm.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "host_rt_hooks.inc"
#include "finder_config.h"
static pthread_mutex_t host_sched_mu = PTHREAD_MUTEX_INITIALIZER; /* held whenever no task is running */
static pthread_cond_t host_sched_cv = PTHREAD_COND_INITIALIZER;

/* ---------------- clock / random / heap ---------------- */
static int64_t h_now_us_ = 1000000;
static int64_t h_tick_off_ = 0;
static void host_set_now_us(int64_t v) { h_now_us_ = v; }
static int64_t host_now_ms(void) { return h_now_us_ / 1000; }
static int64_t host_now_us(void) { return h_now_us_; }
int64_t esp_timer_get_time(void) { return h_now_us_; }
TickType_t xTaskGetTickCount(void)
{
    /* Virtual FreeRTOS tick: 0 at task start, 1 tick == 1 ms (portTICK =
     * 1000 Hz like the product config). */
    return (TickType_t)host_now_ms();
}
void vTaskDelay(TickType_t ticks);

static uint8_t host_rng[4096];
static size_t host_rng_pos = 0;
static bool host_rng_seeded = false;
void esp_fill_random(void *buf, size_t len)
{
    if (!host_rng_seeded) {
        uint64_t x = 0x9e3779b97f4a7c15ULL;
        host_rng_seeded = true;
        for (size_t i = 0; i < sizeof(host_rng); i++) {
            x ^= x << 13; x ^= x >> 7; x ^= x << 17;
            host_rng[i] = (uint8_t)(x & 0xFF);
        }
        host_rng_pos = 0;
    }
    uint8_t *out = (uint8_t *)buf;
    for (size_t i = 0; i < len; i++) {
        out[i] = host_rng[host_rng_pos % sizeof(host_rng)];
        host_rng_pos++;
    }
}
void *heap_caps_calloc(size_t n, size_t size, uint32_t caps) { (void)caps; return calloc(n, size); }
void *heap_caps_malloc(size_t size, uint32_t caps) { (void)caps; return malloc(size); }

/* ---------------- polled FreeRTOS model ---------------- */
#define HOST_MAX_TASKS 8
typedef struct host_task {
    TaskFunction_t fn;
    int state;              /* 0 ready, 1 blocked on sem, 2 blocked on delay, 3 done */
    void *wait_obj;
    int64_t wake_ms;
    int id;
    int prio;
    int started;
    int task_waits_rx;      /* delayed inside the empty-read poll */
    pthread_cond_t cv;
    int go;
    int joined;
    pthread_t th;
    pthread_cond_t park_cv;
    pthread_mutex_t park_mu;
    int park_go;
    unsigned long go_serial; /* host_go window the task is currently running in */
    /* HOST_REAL_RESP_WAIT (15R4A-1, host-only): true firmware-wait model.
     * A semaphore take with a deadline that is not a portMAX_DELAY lock is
     * a real wait: the task stays parked until an xSemaphoreGive wakes it;
     * the virtual-time scheduler never times it out.  A task in a real wait
     * owns the virtual-time clock: the clock only advances to the main
     * thread's deadline when no task is running or parked in a real wait. */
    int real_wait_armed;
    int real_wait_expired;
    int real_wait_woken;
    int stop_real_wait;     /* watchdog release of the scheduler loop */
    TickType_t wait_ticks;  /* last blocking wait length */
    int stop_block_wait;    /* parked inside the STOP_BLOCK fixture wait */
    unsigned long wait_info;
    const char *name;
} host_task_t;
/* 15R4B-3 host-only: CAPSNAP2 task table state, " t<id>=<prio>:<state>" per
 * task (0 ready, 1 blocked on sem, 2 delayed, 3 done).  Captured by
 * host_snap2_capture() when the CAPSNAP2 command runs (the scheduler is idle
 * then) and emitted with plain straight-line code; printf varargs / indexed
 * loops over the task array mis-printed shifted values in this clang debug
 * harness build. */
static int host_stop_block_flag = 0;
int host_block_idx = 0;

typedef struct host_sem {
    int kind;               /* 0 binary, 1 mutex */
    int count;
    host_task_t *waiters[8];
    int nwaiters;
} host_sem_t;

static host_sem_t host_sems[64];
static host_sem_t host_lock_wake_static_obj;   /* 15R4B-3 fixture wake semaphore object */
static host_sem_t *host_stop_sem_v = NULL;
static volatile int host_stop_serve_yield = 0;
static volatile int host_capall_press_pending = 0;
static int host_capforce_skip_once = 0;
static int host_stop_serve_active = 0;
static int host_force_worker_run = 0;
/* host-only fixture: CAPFORCE makes a task waiting on s_stop_sem (the STOP
 * worker in its 20 ms idle poll) re-run its blocking take, which consumes the
 * pending STOP semaphore give exactly as a real give wakes the worker would.
 * Used by the bind+press cycle of the R4A-2 fixtures around CAPRUN. */
unsigned long host_sem_base_leak = 0;
static int host_sem_next = 0;
/* non-static (15R4B): the product's HOST_RT_HOOKS observation section
 * declares it (extern) for the TX-hook task ids */
host_task_t *host_cur_task = NULL;
int host_task_id_of(void) { return host_cur_task ? host_cur_task->id : -1; }
static int host_debug_rt = 0;
static int host_dbg_read = 0;
/* A firmware function may block on any mutex/semaphore in any state (not
 * only while the task is waiting on a reply): switch back to the
 * scheduler on every blocking take and resume the task later. */
static void host_sched_sem_post(void);
static void host_resume_wait(void);
static void host_resume_post(void);
static int host_dbg_sched;
static int host_dbg_waits_rx = 0;
static unsigned long host_go_serial = 0;
int host_in_run = 0;
static int host_in_run_one = 0;   /* set while a forced TOP-LEVEL host_run_one is executing */
/* 15R4B-3 host-only lock-holder fixture state (see host_stoplock_give_hook
 * and the LOCK_HOLD/LOCK_RUN/LOCK_RELEASE commands). */
static int host_lock_armed;              /* LOCK_HOLD armed, waiting for the release hook */
static volatile int host_lock_mode;      /* 0 idle, 1 armed (waiting for the link task release), 2 holding */
static int host_lock_release_pending;    /* LOCK_RELEASE was issued; holder not run yet */
static SemaphoreHandle_t host_lock_sem;  /* s_stop_lock handle (from the product chain section) */
static host_sem_t *host_lock_wake_v;     /* fixture wake semaphore of the parked holder */
static long long host_lock_arm_ms;       /* virtual time of LOCK_HOLD */
static int host_lock_parked_ev;          /* times the fixture parked the holder */
static int host_lock_park_hits;          /* times the release hook parked the holder */
static host_task_t *host_lock_t2;        /* the real link task (id 2) */
static SemaphoreHandle_t host_lock_wake; /* fixture wake semaphore object */
static host_task_t host_tasks[HOST_MAX_TASKS];   /* 15R4B-3: early declaration (defined below) */
/* 15R4B-3 lock-holder fixture helpers (host-only; defined before the
 * scheduler switch so the park site can call them). */
static void host_go(host_task_t *t);
static void host_switch_to_scheduler(host_task_t *t)
{
    (void)t;
    host_task_t *me = host_cur_task;
    /* Running task: park on our own CV under park_mu, then post the handback
     * (the scheduler does not wake us again until it targets us with
     * park_go for a later run). */
    if (host_dbg_sched) { fprintf(stderr, "RFBLOCK id=%d t=%lld ret=%p\n", me ? me->id : -1, (long long)host_now_ms(), __builtin_return_address(0)); fflush(stderr); }
    pthread_mutex_lock(&me->park_mu);
    host_sched_sem_post();
    while (!me->park_go) pthread_cond_wait(&me->park_cv, &me->park_mu);
    me->park_go = 0;
    pthread_mutex_unlock(&me->park_mu);
    /* A task that returns from vTaskDelay / a blocking take here means the
     * scheduler ran it again: a new host_go window owns it (see host_go). */
    if (host_go_serial != me->go_serial) {
        me->go_serial = host_go_serial;
        host_in_run = 1;
    }
    if (host_dbg_sched || host_debug_rt == 6) { fprintf(stderr, "RFRESUMED id=%d t=%lld park=%p cur=%p\n", me ? me->id : -1, (long long)host_now_ms(), (void*)me, (void*)host_cur_task); fflush(stderr); }
}
static int host_task_count = 0;
/* 15R4B-3 host-only: CAPSNAP2 task-state table " t<id>=<prio>:<state>" per task
 * (0 ready, 1 blocked on sem, 2 delayed, 3 done), captured when the CAPSNAP2
 * command runs (the scheduler is idle then) and emitted as plain bytes.
 * The formatter keeps the row construction separate from the task-array
 * reads so the table is printed from the values captured here. */
static char host_snap2_out[256];
static void host_snap2_capture(void)
{
    /* 15R4B-3 host-only: " t<id>=<prio>:<state>" for each spawned task, e.g.
     * " t1=07:0 t2=06:2" (state: 0 ready, 1 blocked on sem, 2 delayed,
     * 3 done).  One straight-line block per task slot: no helpers, no loops
     * over the array and no printf (a helper call / indexed field read here
     * was miscompiled in this clang -O0 harness build).  ids/prios/state
     * are printed on two digits with a three-digit prio field. */
    int n = 0;
#define SNAP2_ONE(H, SLOT) do { \
        if (host_task_count > (SLOT)) { \
            unsigned id_ = (unsigned)(H).id, pr_ = (unsigned)(H).prio, st_ = (unsigned)(H).state; \
            char d_[24]; int k_ = 0; \
            d_[k_++] = ' '; d_[k_++] = 't'; \
            d_[k_++] = '0' + (char)((id_ / 10u) % 10u); d_[k_++] = '0' + (char)(id_ % 10u); \
            d_[k_++] = '='; \
            d_[k_++] = '0' + (char)((pr_ / 100u) % 10u); d_[k_++] = '0' + (char)((pr_ / 10u) % 10u); d_[k_++] = '0' + (char)(pr_ % 10u); \
            d_[k_++] = ':'; \
            d_[k_++] = '0' + (char)((st_ / 10u) % 10u); d_[k_++] = '0' + (char)(st_ % 10u); \
            for (int m_ = 0; m_ < k_; m_++) host_snap2_out[n++] = d_[m_]; \
        } \
    } while (0)
    SNAP2_ONE(host_tasks[0], 0);
    SNAP2_ONE(host_tasks[1], 1);
    SNAP2_ONE(host_tasks[2], 2);
    SNAP2_ONE(host_tasks[3], 3);
    SNAP2_ONE(host_tasks[4], 4);
    SNAP2_ONE(host_tasks[5], 5);
    SNAP2_ONE(host_tasks[6], 6);
    SNAP2_ONE(host_tasks[7], 7);
#undef SNAP2_ONE
    host_snap2_out[n] = 0;
}
static int host_task_id_next = 0;
static long host_take_calls = 0;
static long host_wait_calls = 0;
static int64_t host_wait_start_ms = -1;
static int64_t host_wait_wake_ms = -1;
static int host_wait_last_task = -1;
static TickType_t host_wait_last_ticks = 0;
static int host_dbg_wait = 0;
static int host_trace_nowait = 0;

SemaphoreHandle_t xSemaphoreCreateBinaryStatic(StaticSemaphore_t *s)
{
    (void)s;
    host_sem_t *h = &host_sems[host_sem_next % 64];
    memset(h, 0, sizeof(*h));
    h->kind = 0;
    h->count = 0;
    host_sem_next++;
    return (SemaphoreHandle_t)h;
}
SemaphoreHandle_t xSemaphoreCreateMutexStatic(StaticSemaphore_t *s)
{
    (void)s;
    host_sem_t *h = &host_sems[host_sem_next % 64];
    memset(h, 0, sizeof(*h));
    h->kind = 1;
    h->count = 1;
    host_sem_next++;
    return (SemaphoreHandle_t)h;
}
static void host_wake(host_task_t *t)
{
    t->real_wait_woken = 1;
    if (t->wait_obj != NULL) {
        host_sem_t *h = (host_sem_t *)t->wait_obj;
        for (int i = 0; i < h->nwaiters; i++) {
            if (h->waiters[i] == t) {
                for (int j = i; j + 1 < h->nwaiters; j++) {
                    h->waiters[j] = h->waiters[j + 1];
                }
                h->nwaiters--;
                break;
            }
        }
    }
    t->wait_obj = NULL;
    t->state = 0;
    t->task_waits_rx = 0;
}
static SemaphoreHandle_t host_tx_lock_obj_chain = NULL;
static SemaphoreHandle_t host_sem_obj_stop = NULL;
static SemaphoreHandle_t host_sem_obj_stoplock = NULL;
void host_tx_lock_acquired_hook(int task_id, int kind);
void host_sem_obj_stop_event_hook(int code, int task_id);
/* host-only observer struct exported by the HOST_RT_HOOKS section of
 * usb_link.c (same layout; used by the CAPSNAP / HOSTCAP commands).  The
 * struct/typedef exist in both variants; the probes are SIM-only. */
typedef struct {
    int stop, sync;
    uint32_t epoch, declared_epoch, link_generation;
    uint16_t diag_seq;
    int cap_state;
    int64_t cap_deadline_ms;
    uint32_t cap_try_gen;
    uint16_t cap_retired[4];
    int fail_streak;
    int64_t next_attempt_ms;
    uint16_t pending_seq;
    int pending_active;
    uint16_t pending_hello_seq;
    uint16_t seq_counter;
    int state, has_secret, session_set, bound_key_set, frame_key_set;
    int stop_ctx_state, stop_ctx_active;
    uint16_t stop_ctx_seq;
    int64_t stop_ctx_deadline_ms;
    uint32_t stop_ctx_generation, link_down;
    char stop_ctx_reason[24];
    int stop_avail, sync_avail, press_last;
} usb_link_host_cap_t;
int usb_link_host_cap_guard_dirty(void);
void usb_link_host_cap_snapshot(usb_link_host_cap_t *out);
static void host_park_holder_in_fixture(void);
static void host_chain_add(int kind, int a, int b);
static void host_stoplock_give_hook(void);
int host_chain_press_now(void);
int host_tx_settle_observe_hook_decl(void);
TickType_t xSemaphoreTake(SemaphoreHandle_t s, TickType_t wait)
{
    host_sem_t *h = (host_sem_t *)s;
    host_take_calls++;

    if (h == NULL) {
        return pdTRUE;
    }
    if (wait == 0) {
        if (h->count > 0) {
            h->count--;
            if (h == host_sem_obj_stop) host_sem_obj_stop_event_hook(3, host_cur_task ? host_cur_task->id : 0);
            return pdTRUE;
        }
        return pdFALSE;
    }
    if (h->count > 0) {
        h->count--;
        if (h == host_tx_lock_obj_chain) host_tx_lock_acquired_hook(host_cur_task ? host_cur_task->id : 0, 0);
        if (h == host_sem_obj_stop) host_sem_obj_stop_event_hook(1, host_cur_task ? host_cur_task->id : 0);
        return pdTRUE;
    }
    host_task_t *t = host_cur_task;
    if (t == NULL) {
        return pdFALSE;
    }
#ifdef HOST_REAL_RESP_WAIT
    int real_finite = (wait != portMAX_DELAY);
#endif
    /* host-only wait-point trace (PHASE15R4A_TRACE_NOWAIT=1): a blocking
     * task parks in a semaphore wait while another task is running. */
    if (host_trace_nowait) {
        fprintf(stderr, "TRCNT t=%lld task=%d wait=%u caller=%p obj=%p\n", (long long)host_now_ms(), t->id, (unsigned)wait, __builtin_return_address(0), (void *)h);
        fflush(stderr);
    }
    if (host_debug_rt == 5) {
        fprintf(stderr, "RTDBG take-block t=%lld task=%d wait=%u\n", (long long)host_now_ms(), t->id, (unsigned)wait);
        fflush(stderr);
    }
    t->state = 1;
    t->wait_obj = h;
    t->wait_ticks = wait;
    t->wait_info = host_take_calls;
    for (int zi = 0; zi < host_task_count; zi++) host_tasks[zi].stop_block_wait = 0;
    if (host_stop_block_flag) { t->stop_block_wait = 1; { extern int host_block_idx; for (int hi = 0; hi < host_task_count; hi++) if (&host_tasks[hi] == t) host_block_idx = hi; }
#ifdef DBG_SB
        fprintf(stderr, "SB tag t=%p id=%d wait=%u\n", (void*)t, t->id, (unsigned)wait);
#endif
    }
    t->wake_ms = (wait == portMAX_DELAY) ? -1 : host_now_ms() +
                 (int64_t)((uint64_t)wait * portTICK_PERIOD_MS);
    host_wait_calls++;
    host_wait_start_ms = host_now_ms();
    host_wait_last_ticks = wait;
    host_wait_last_task = t->id;
    if (h->nwaiters < 8) {
        h->waiters[h->nwaiters++] = t;
    }
    if (host_dbg_wait) { fprintf(stderr, "RFWAIT task=%d t=%lld take=%ld wait=%u ret=%p\n", t->id, (long long)host_now_ms(), host_take_calls, (unsigned)wait, __builtin_return_address(0)); fflush(stderr); }
    if (host_debug_rt == 7 && wait != 0) { fprintf(stderr, "RTBLOCK t=%lld task=%d wait=%u obj=%p is_stop_sem=%d stop_count=%d\n", (long long)host_now_ms(), t->id, (unsigned)wait, (void*)h, (int)(h == host_stop_sem_v), host_stop_sem_v ? host_stop_sem_v->count : -1); fflush(stderr); }
#ifdef HOST_REAL_RESP_WAIT
    if (real_finite) {
        /* Real firmware semantics: only a give (host_wake from
         * xSemaphoreGive) or the scheduler's deadline watchdog wakes this
         * wait. */
        t->real_wait_armed = 1;
        t->real_wait_woken = 0;
        t->real_wait_expired = 0;
    }
#endif
#ifdef HOST_REAL_RESP_WAIT
    int real_armed = real_finite;
    if (real_finite) {
        t->real_wait_armed = 1;
        t->real_wait_woken = 0;
    }
#endif
    host_switch_to_scheduler(t);
    host_wait_wake_ms = host_now_ms();
    if (h == host_tx_lock_obj_chain && t->wait_obj != h) host_tx_lock_acquired_hook(t->id, 1);
    if (h == host_sem_obj_stop && t->wait_obj != h) host_sem_obj_stop_event_hook(1, t->id);
#ifdef HOST_REAL_RESP_WAIT
    if (real_finite && real_armed) {
        t->real_wait_armed = 0;
        if (!t->real_wait_woken) {
            return pdFALSE;   /* the wait expired at its nominal deadline */
        }
        return pdTRUE;
    }
#endif
    return pdTRUE;   /* woken by xSemaphoreGive via host_wake: ownership transferred */
}
BaseType_t xSemaphoreGive(SemaphoreHandle_t s)
{
    host_sem_t *h = (host_sem_t *)s;
    if (h == NULL) {
        return pdTRUE;
    }
    /* 15R4B-3 lock-holder fixture: while armed (mode 1) the link task's
     * own give of s_stop_lock is swallowed: the mutex token stays with the
     * link task and the task is parked by the fixture (release hook) until
     * LOCK_RELEASE; the give still calls the acquisition hook below so the
     * chain trace sees the release exactly as in firmware. */
    if (h == host_sem_obj_stoplock && host_lock_mode == 1 && host_lock_t2 != NULL &&
        host_cur_task == host_lock_t2) {
        host_park_holder_in_fixture();
        host_chain_add(9, 1, host_cur_task ? host_cur_task->id : 0);
        return pdTRUE;
    }
    if (host_debug_rt == 7 && h == host_stop_sem_v) { fprintf(stderr, "RTGIVE t=%lld stop_sem=%p nwaiters=%d count=%d task=%d\n", (long long)host_now_ms(), (void*)h, h->nwaiters, h->count, host_cur_task ? host_cur_task->id : -1); fflush(stderr); }
    if (h->nwaiters > 0) {
        /* FreeRTOS: wake the highest-priority waiter (FIFO among equals). */
        int best = 0;
        for (int j = 1; j < h->nwaiters; j++) {
            if (h->waiters[j]->prio > h->waiters[best]->prio ||
                (h->waiters[j]->prio == h->waiters[best]->prio &&
                 h->waiters[j]->id < h->waiters[best]->id)) {
                best = j;
            }
        }
        host_task_t *t = h->waiters[best];
        for (int j = best; j + 1 < h->nwaiters; j++) {
            h->waiters[j] = h->waiters[j + 1];
        }
        h->nwaiters--;
        t->wait_obj = NULL;
        t->state = 0;
        t->task_waits_rx = 0;
        if (h == host_tx_lock_obj_chain) host_tx_lock_acquired_hook(t->id, 2);
        if (h == host_sem_obj_stop) host_sem_obj_stop_event_hook(5, host_cur_task ? host_cur_task->id : 0);
        if (h == host_sem_obj_stoplock) host_stoplock_give_hook();
        return pdTRUE;
    }
    h->count = 1;
    if (h == host_sem_obj_stop) host_sem_obj_stop_event_hook(5, host_cur_task ? host_cur_task->id : 0);
    if (h == host_sem_obj_stoplock) host_stoplock_give_hook();
    return pdTRUE;
}
/* Tasks created through FreeRTOS (usb_link.c's own xTaskCreate calls) are
 * registered here as *inactive* placeholders; the harness' main() later
 * spawns the recorded entry points as active tasks. */
static TaskHandle_t host_add_task(TaskFunction_t fn)
{
    (void)fn;
    return &host_tasks[0];
}
/* usb_link_start() records the firmware task entry points; the harness runs
 * them from the scheduler with its own context (stack) instead of a real
 * FreeRTOS task. */
static TaskFunction_t host_created_fns[HOST_MAX_TASKS];
static int host_created_prio[HOST_MAX_TASKS];
static const char *host_created_names[HOST_MAX_TASKS];
static int host_created_n = 0;
TaskHandle_t xTaskCreateStatic(TaskFunction_t fn, const char *name, uint32_t stack,
                               void *arg, unsigned prio, StackType_t *stackbuf,
                               StaticTask_t *tcb)
{
    (void)name; (void)stack; (void)arg; (void)stackbuf; (void)tcb;
    if (host_created_n < HOST_MAX_TASKS) {
        host_created_fns[host_created_n] = fn;
        host_created_prio[host_created_n] = (int)prio;
        host_created_names[host_created_n] = name;
        host_created_n++;
    }
    return &host_tasks[0];
}
BaseType_t xTaskCreatePinnedToCore(TaskFunction_t fn, const char *name, uint32_t stack,
                                   void *arg, unsigned prio, TaskHandle_t *out, int core)
{
    (void)name; (void)stack; (void)arg; (void)core;
    if (host_created_n < HOST_MAX_TASKS) {
        host_created_fns[host_created_n] = fn;
        host_created_prio[host_created_n] = (int)prio;
        host_created_names[host_created_n] = name;
        host_created_n++;
    }
    if (out) *out = &host_tasks[0];
    return pdPASS;
}
void vTaskDelay(TickType_t ticks)
{
    host_task_t *t = host_cur_task;
    if (t == NULL) {
        return;
    }
    if (host_debug_rt == 4) { fprintf(stderr, "RTDBG vTaskDelay(%u) from %p ret=%p\n", (unsigned)ticks, __builtin_return_address(0), __builtin_return_address(1)); fflush(stderr); }
    t->state = 2;
    t->wait_obj = NULL;
    t->wake_ms = host_now_ms() + (int64_t)((uint64_t)ticks * portTICK_PERIOD_MS);
    t->task_waits_rx = host_dbg_waits_rx;
    if (host_stop_serve_yield && t->prio < 7 && t->task_waits_rx == 0 && ticks >= 4) {
        /* a STOP was pressed and the higher-priority STOP worker is runnable:
         * preempt the link task before its 4 ms idle sleep (no virtual time
         * passes before the STOP frame is sent).  Run the worker at once
         * inside this virtual instant (the link task is parked while it
         * runs), then let the link task's sleep begin. */
        host_task_t *wk = NULL;
        for (int wi = 0; wi < host_task_count; wi++) {
            host_task_t *wt = &host_tasks[wi];
            if (wt->state == 0 && wt->prio >= 7) { wk = wt; break; }
        }
        if (wk != NULL) {
            if (host_debug_rt == 7) { fprintf(stderr, "RTYIELD-PREEMPT task=%d worker=%d t=%lld\n", t->id, wk->id, (long long)host_now_ms()); fflush(stderr); }
            t->state = 0;
            t->wake_ms = host_now_ms();
            host_switch_to_scheduler(t);   /* park the link task; the loop picks the worker next */
            return;
        }
    }
    if (host_dbg_sched) { fprintf(stderr, "RFDELAY id=%d ticks=%u t=%lld rx=%d\n", t->id, (unsigned)ticks, (long long)host_now_ms(), t->task_waits_rx); fflush(stderr); }
    if (host_debug_rt == 7) { fprintf(stderr, "RTDELAY id=%d ticks=%u t=%lld rx=%d\n", t->id, (unsigned)ticks, (long long)host_now_ms(), t->task_waits_rx); fflush(stderr); }
    if (host_debug_rt == 3) { fprintf(stderr, "RTDBG delay ticks=%u t=%lld cur=%p\n", (unsigned)ticks, (long long)host_now_ms(), (void *)t); fflush(stderr); }
    host_switch_to_scheduler(t);
}
static void host_internal_delay(int ms)
{
    host_task_t *t = host_cur_task;
    if (t == NULL) return;
    /* Yield for one scheduler window: state 2 (delay) wakes at now+ms.  When
     * called while the task is a registered semaphore waiter (state 1) the
     * wait registration stays in place so a give can still wake it. */
    int64_t until = host_now_ms() + ms;
    if (t->wake_ms < 0 || t->wake_ms > until) t->wake_ms = until;
    if (t->state == 0) t->state = 2;
    host_switch_to_scheduler(t);
    if (host_go_serial != t->go_serial) { t->go_serial = host_go_serial; host_in_run = 1; }
}
void vTaskDelete(TaskHandle_t h)
{
    if (host_debug_rt == 3) { fprintf(stderr, "RTDBG vTaskDelete %p cur=%p t=%lld\n", h, (void *)host_cur_task, (long long)host_now_ms()); fflush(stderr); }
    host_task_t *t = host_cur_task;
    if (t != NULL) {
        t->state = 3;
        host_sched_sem_post();
        for (;;) pthread_cond_wait(&t->cv, &host_sched_mu);
    }
}

/* ---------------- NVS (in-memory secret only) ---------------- */
static uint8_t host_nvs_secret[32];
static bool host_nvs_secret_ok = false;
esp_err_t nvs_flash_init(void) { return ESP_OK; }
esp_err_t nvs_flash_erase(void) { return ESP_OK; }
esp_err_t nvs_open(const char *ns, int mode, nvs_handle_t *h) { (void)ns; (void)mode; if (h) *h = 0; return ESP_OK; }
static char host_nvs_device_id[65] = "";
esp_err_t nvs_get_str(nvs_handle_t h, const char *k, char *out, size_t *len)
{
    (void)h; (void)k;
    /* Temporary fictitious identity for the offline harness only (in-memory
     * NVS replacement): the device id set by main() from PHASE15R4A_DEVICE_ID
     * so the firmware's loaded identity equals the simulated device. */
    if (host_nvs_device_id[0] == '\0' || out == NULL || len == NULL) return ESP_ERR_NVS_NOT_FOUND;
    size_t need = strlen(host_nvs_device_id) + 1;
    if (*len < need) return ESP_ERR_INVALID_ARG;
    memcpy(out, host_nvs_device_id, need);
    *len = need;
    return ESP_OK;
}
esp_err_t nvs_set_str(nvs_handle_t h, const char *k, const char *v) { (void)h; (void)k; (void)v; return ESP_OK; }
esp_err_t nvs_get_blob(nvs_handle_t h, const char *k, void *out, size_t *len)
{
    (void)h; (void)k;
    if (!host_nvs_secret_ok) return ESP_ERR_NVS_NOT_FOUND;
    if (out) memcpy(out, host_nvs_secret, 32);
    if (len) *len = 32;
    return ESP_OK;
}
esp_err_t nvs_set_blob(nvs_handle_t h, const char *k, const void *v, size_t len) { (void)h; (void)k; (void)v; (void)len; return ESP_OK; }
esp_err_t nvs_erase_key(nvs_handle_t h, const char *k) { (void)h; (void)k; return ESP_OK; }
esp_err_t nvs_commit(nvs_handle_t h) { (void)h; return ESP_OK; }
void nvs_close(nvs_handle_t h) { (void)h; }

/* 15R4B-7: backtrace() is a glibc extension; musl and MinGW-w64 (the MSYS2
 * UCRT64 gcc used on Windows CI) ship no <execinfo.h>.  Without it the debug
 * dump prints a marker line instead; nothing in the tests depends on it. */
#if defined(__has_include)
# if __has_include(<execinfo.h>)
#  define HOST_HAVE_EXECINFO 1
# endif
#elif defined(__GLIBC__) || defined(__APPLE__)
# define HOST_HAVE_EXECINFO 1
#endif
#ifdef HOST_HAVE_EXECINFO
#include <execinfo.h>
#endif
static void host_bt_dump(void)
{
#ifdef HOST_HAVE_EXECINFO
    void *bt[24];
    int n = backtrace(bt, 24);
    backtrace_symbols_fd(bt, n, 2);
#else
    fprintf(stderr, "host_bt_dump: no execinfo.h on this host\n");
#endif
}
/* ---------------- TinyUSB CDC endpoint (byte queues) ---------------- */
#define RXQ_CAP (256 * 1024)
#define TXLOG_CAP (256 * 1024)
static uint8_t host_rxq[RXQ_CAP];
static size_t host_rxq_head = 0, host_rxq_tail = 0;
long host_rx_reads = 0;
static long host_rx_timeouts = 0;
static size_t host_rx_chunk_max = 0;
static uint8_t host_txlog[TXLOG_CAP];
static size_t host_txlog_len = 0;
static long host_tx_writes = 0;
static long host_tx_flushes = 0;
static int host_in_pump = 0;
static int host_restore_outside = 0;   /* GATEWAKE: the parked frame was already sent */
const char *host_line = "";
#define TXRING_CAP 262144
static uint8_t host_txring[TXRING_CAP];
static size_t host_txring_tail = 0, host_txring_head = 0;

static size_t rq_count(void) { return host_rxq_head - host_rxq_tail; }
static void rq_push_hex(const char *hex)
{
    size_t n = strlen(hex);
    if (n % 2 != 0) {
        printf("ERR odd hex\n"); fflush(stdout); return;
    }
    /* 15R4A-3 host-only: fixed ring with modular indexing (a long session
     * with the continuous 120 ms heartbeats must not run off the end of
     * the buffer).  Bytes are overwritten oldest-first when the ring is
     * full (never happens below the test's own guard). */
    for (size_t i = 0; i + 1 < n; i += 2) {
        unsigned v = 0;
        if (sscanf(hex + i, "%2x", &v) != 1) return;
        if (host_rxq_head - host_rxq_tail >= RXQ_CAP) host_rxq_tail++;
        host_rxq[(host_rxq_head++) % RXQ_CAP] = (uint8_t)v;
    }
}
extern int host_tx_delay_ms;
extern long host_delay_ms_beacons;
extern int host_gate_gate_waiting;
extern int host_gate_wait_entry;
extern volatile host_task_t *host_gate_res_task;
extern volatile int host_gate_done;

esp_err_t tinyusb_cdcacm_read(int itf, uint8_t *buf, size_t len, size_t *out)
{
    (void)itf;
    if (out) *out = 0;
    size_t have = rq_count();
    if (host_dbg_read) fprintf(stderr, "RFRD have=%zu t=%lld cur=%s\n", have, (long long)host_now_ms(), host_cur_task ? (host_cur_task->id==1?"w":"rx") : "none");
    if (host_debug_rt == 5 && have > 0) { fprintf(stderr, "RTDBG read have=%zu t=%lld\n", have, (long long)host_now_ms()); fflush(stderr); }
    if (have == 0) {
        if (host_debug_rt == 7) { fprintf(stderr, "RTRXEMPTY t=%lld cur=%s\n", (long long)host_now_ms(), host_cur_task ? (host_cur_task->id == 1 ? "w" : host_cur_task->id == 2 ? "rx" : "t?") : "main"); fflush(stderr); }
        if (!host_restore_outside) host_rx_timeouts++;
        /* the preemption point for a pending higher-priority STOP worker is
         * handled in vTaskDelay (link task idle sleep) */
        if (host_cur_task != NULL) {
            /* Empty endpoint: the link task waits 1 ms of virtual time (a
             * non-blocking poll xSemaphoreTake(rx,0) + vTaskDelay(1) in the
             * firmware RX loop). */
            if (host_tx_delay_ms > 0 && host_gate_gate_waiting && !host_gate_wait_entry &&
                host_cur_task != host_gate_res_task && host_gate_done == 0) {
                /* A different task (the idle link task) is polling RX while
                 * the request task sits in its reply wait: the request waits
                 * on a semaphore, not on the RX poll thread. */
                host_delay_ms_beacons++;
            }
            if (host_debug_rt == 5) { fprintf(stderr, "RTDBG rxframe-done t=%lld\n", (long long)host_now_ms()); fflush(stderr); }
            host_dbg_waits_rx = 1;
            {
                extern int host_dbg_read;
                if (host_dbg_read) fprintf(stderr, "RFRD-delay t=%lld cur=%d\n", (long long)host_now_ms(), host_cur_task->id);
            }
            {
                int64_t w0 = host_now_ms();
                host_delay(1);
                /* empty-endpoint poll: the RX task waited 1 ms on the endpoint
                 * (documentation counters; not a task ownership field) */
                if (host_now_ms() > w0) { host_wait_start_ms = w0; host_wait_wake_ms = host_now_ms(); host_wait_last_task = host_cur_task->id; host_wait_last_ticks = 1; }
            }
            host_dbg_waits_rx = 0;
            {
                extern int host_dbg_read;
                if (host_dbg_read) fprintf(stderr, "RFRD-delay-ret t=%lld cur=%d\n", (long long)host_now_ms(), host_cur_task->id);
            }
        }
        return ESP_ERR_TIMEOUT;
    }
    size_t n = have < len ? have : len;
    memcpy(buf, host_rxq + (host_rxq_tail % RXQ_CAP), n);
    host_rxq_tail += n;
    host_rx_reads++;
    if (host_debug_rt == 5) { fprintf(stderr, "RTDBG cdc-read n=%zu t=%lld head=%zu tail=%zu\n", n, (long long)host_now_ms(), host_rxq_head, host_rxq_tail); fflush(stderr); }
    if (n > host_rx_chunk_max) host_rx_chunk_max = n;
    if (out) *out = n;
    return ESP_OK;
}
size_t tinyusb_cdcacm_write_queue(int itf, const uint8_t *data, size_t size)
{
    (void)itf;
    host_tx_writes++;
    if (host_debug_rt && host_txlog_len == 0) {
        fprintf(stderr, "RTDBG txq t=%lld size=%zu first=%02x\n", (long long)host_now_ms(), size, size ? data[0] : 0); fflush(stderr);
    }
    if (host_txlog_len + size > TXLOG_CAP) {
        return 0;
    }
    if (host_debug_rt == 7) { fprintf(stderr, "RTWRITE t=%lld task=%d size=%zu head=%zu tail=%zu\n", (long long)host_now_ms(), host_cur_task ? host_cur_task->id : -1, size, host_txring_head, host_txring_tail); fflush(stderr); }
    memcpy(host_txlog + host_txlog_len, data, size);
    host_txlog_len += size;
    for (size_t k = 0; k < size; k++) {
        if (host_txring_head - host_txring_tail >= TXRING_CAP) break;
        host_txring[host_txring_head % TXRING_CAP] = data[k];
        host_txring_head++;
    }
    return size;
}
esp_err_t tinyusb_cdcacm_write_flush(int itf, unsigned timeout_ticks)
{
    (void)itf; (void)timeout_ticks;
    host_tx_flushes++;
    return ESP_OK;
}

/* ---------------- real SHA-256 + HMAC-SHA256 for mbedtls calls ---------------- */
typedef struct { uint32_t h[8]; uint64_t len; uint8_t buf[64]; size_t n; } host_sha256_t;
static uint32_t host_rotr(uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }
static void host_sha256_block(host_sha256_t *c, const uint8_t *p)
{
    static const uint32_t K[64] = {
        0x428a2f98u,0x71374491u,0xb5c0fbcfu,0xe9b5dba5u,0x3956c25bu,0x59f111f1u,0x923f82a4u,0xab1c5ed5u,
        0xd807aa98u,0x12835b01u,0x243185beu,0x550c7dc3u,0x72be5d74u,0x80deb1feu,0x9bdc06a7u,0xc19bf174u,
        0xe49b69c1u,0xefbe4786u,0x0fc19dc6u,0x240ca1ccu,0x2de92c6fu,0x4a7484aau,0x5cb0a9dcu,0x76f988dau,
        0x983e5152u,0xa831c66du,0xb00327c8u,0xbf597fc7u,0xc6e00bf3u,0xd5a79147u,0x06ca6351u,0x14292967u,
        0x27b70a85u,0x2e1b2138u,0x4d2c6dfcu,0x53380d13u,0x650a7354u,0x766a0abbu,0x81c2c92eu,0x92722c85u,
        0xa2bfe8a1u,0xa81a664bu,0xc24b8b70u,0xc76c51a3u,0xd192e819u,0xd6990624u,0xf40e3585u,0x106aa070u,
        0x19a4c116u,0x1e376c08u,0x2748774cu,0x34b0bcb5u,0x391c0cb3u,0x4ed8aa4au,0x5b9cca4fu,0x682e6ff3u,
        0x748f82eeu,0x78a5636fu,0x84c87814u,0x8cc70208u,0x90befffau,0xa4506cebu,0xbef9a3f7u,0xc67178f2u};
    uint32_t w[64];
    for (int i = 0; i < 16; i++) {
        w[i] = ((uint32_t)p[i*4]<<24)|((uint32_t)p[i*4+1]<<16)|((uint32_t)p[i*4+2]<<8)|p[i*4+3];
    }
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = host_rotr(w[i-15],7)^host_rotr(w[i-15],18)^(w[i-15]>>3);
        uint32_t s1 = host_rotr(w[i-2],17)^host_rotr(w[i-2],19)^(w[i-2]>>10);
        w[i] = w[i-16] + s0 + w[i-7] + s1;
    }
    uint32_t a=c->h[0],b=c->h[1],cc=c->h[2],d=c->h[3],e=c->h[4],f=c->h[5],g=c->h[6],h=c->h[7];
    for (int i = 0; i < 64; i++) {
        uint32_t S1 = host_rotr(e,6)^host_rotr(e,11)^host_rotr(e,25);
        uint32_t ch = (e&f)^(~e&g);
        uint32_t t1 = h + S1 + ch + K[i] + w[i];
        uint32_t S0 = host_rotr(a,2)^host_rotr(a,13)^host_rotr(a,22);
        uint32_t maj = (a&b)^(a&cc)^(b&cc);
        uint32_t t2 = S0 + maj;
        h=g; g=f; f=e; e=d+t1; d=cc; cc=b; b=a; a=t1+t2;
    }
    c->h[0]+=a;c->h[1]+=b;c->h[2]+=cc;c->h[3]+=d;c->h[4]+=e;c->h[5]+=f;c->h[6]+=g;c->h[7]+=h;
}
static void host_sha256_init(host_sha256_t *c)
{
    c->h[0]=0x6a09e667u;c->h[1]=0xbb67ae85u;c->h[2]=0x3c6ef372u;c->h[3]=0xa54ff53au;
    c->h[4]=0x510e527fu;c->h[5]=0x9b05688cu;c->h[6]=0x1f83d9abu;c->h[7]=0x5be0cd19u;
    c->len=0;c->n=0;
}
static void host_sha256_update(host_sha256_t *c, const uint8_t *in, size_t len)
{
    c->len += len;
    while (len > 0) {
        size_t take = 64 - c->n; if (take > len) take = len;
        memcpy(c->buf + c->n, in, take); c->n += take; in += take; len -= take;
        if (c->n == 64) { host_sha256_block(c, c->buf); c->n = 0; }
    }
}
static void host_sha256_finish(host_sha256_t *c, uint8_t out[32])
{
    uint64_t bits = c->len * 8;
    uint8_t pad[72]; size_t pl = 0;
    pad[pl++] = 0x80;
    while (((c->len + pl) % 64) != 56) pad[pl++] = 0;
    for (int i = 7; i >= 0; i--) pad[pl++] = (uint8_t)(bits >> (i * 8));
    host_sha256_update(c, pad, pl);
    for (int i = 0; i < 8; i++) {
        out[i*4] = (uint8_t)(c->h[i] >> 24); out[i*4+1] = (uint8_t)(c->h[i] >> 16);
        out[i*4+2] = (uint8_t)(c->h[i] >> 8); out[i*4+3] = (uint8_t)c->h[i];
    }
}
void mbedtls_sha256_init(mbedtls_sha256_context *ctx) { host_sha256_init((host_sha256_t *)ctx); }
void mbedtls_sha256_free(mbedtls_sha256_context *ctx) { (void)ctx; }
int mbedtls_sha256_starts(mbedtls_sha256_context *ctx, int is224) { (void)is224; host_sha256_init((host_sha256_t *)ctx); return 0; }
int mbedtls_sha256_update(mbedtls_sha256_context *ctx, const unsigned char *in, size_t ilen) { host_sha256_update((host_sha256_t *)ctx, in, ilen); return 0; }
int mbedtls_sha256_finish(mbedtls_sha256_context *ctx, unsigned char *out) { host_sha256_finish((host_sha256_t *)ctx, out); return 0; }
int mbedtls_sha256(const unsigned char *in, size_t len, unsigned char *out, int is224) { host_sha256_t ctx; (void)is224; host_sha256_init(&ctx); host_sha256_update(&ctx, in, len); host_sha256_finish(&ctx, out); return 0; }

typedef struct { uint8_t key[64]; host_sha256_t inner; } host_hmac_t;
const mbedtls_md_info_t *mbedtls_md_info_from_type(int type) { (void)type; return (const mbedtls_md_info_t *)1; }
int mbedtls_md_setup(mbedtls_md_context_t *ctx, const mbedtls_md_info_t *info, int hmac)
{
    (void)info;
    if (hmac) {
        memset(ctx, 0, sizeof(host_hmac_t) < sizeof(*ctx) ? sizeof(*ctx) : sizeof(host_hmac_t));
    }
    return 0;
}
int mbedtls_md_hmac_starts(mbedtls_md_context_t *ctx, const unsigned char *key, size_t klen)
{
    host_hmac_t *h = (host_hmac_t *)ctx;
    uint8_t kb[64];
    memset(kb, 0, sizeof(kb));
    if (klen > 64) {
        host_sha256_t c;
        host_sha256_init(&c);
        host_sha256_update(&c, key, klen);
        host_sha256_finish(&c, kb);
    } else {
        memcpy(kb, key, klen);
    }
    for (int i = 0; i < 64; i++) h->key[i] = kb[i] ^ 0x36;
    host_sha256_init(&h->inner);
    host_sha256_update(&h->inner, h->key, 64);
    return 0;
}
int mbedtls_md_hmac_update(mbedtls_md_context_t *ctx, const unsigned char *in, size_t ilen)
{
    host_hmac_t *h = (host_hmac_t *)ctx;
    host_sha256_update(&h->inner, in, ilen);
    return 0;
}
int mbedtls_md_hmac_finish(mbedtls_md_context_t *ctx, unsigned char *out)
{
    host_hmac_t *h = (host_hmac_t *)ctx;
    uint8_t inner[32], opad[64], digest[32];
    host_sha256_t c;
    host_sha256_finish(&h->inner, inner);
    for (int i = 0; i < 64; i++) opad[i] = h->key[i] ^ 0x6a;
    host_sha256_init(&c);
    host_sha256_update(&c, opad, 64);
    host_sha256_update(&c, inner, 32);
    host_sha256_finish(&c, digest);
    memcpy(out, digest, 32);
    return 0;
}
void mbedtls_md_free(mbedtls_md_context_t *ctx) { (void)ctx; }

/* ---------------- the real firmware link module ---------------- */
#ifdef HOST_RT_TRACE
#include <stdio.h>
#endif
/* Host coordination: blocking semaphores, priority dispatch, virtual time.
 * Product firmware uses the real FreeRTOS; this harness links the host
 * RTOS model below (the product file only sees it under HOST_RT_HOOKS). */
/* 15R4B: the raw-frame TU declares usb_link_host_cap_t (CAPSNAP layout)
 * before including the product; the product's SIM snapshot probes use it. */
#define HOST_RT_CAP_SNAPSHOT 1
extern bool s_host_blocking_enabled;
extern void host_task_enter(void);
extern void host_task_rx_wait(void);
extern BaseType_t host_take(SemaphoreHandle_t s, TickType_t wait);
extern BaseType_t host_give(SemaphoreHandle_t s);
extern void host_delay(TickType_t ticks);
/* 15R4B: the product's H_TAKE/H_GIVE/H_DELAY wrappers (host_rt_hooks.inc),
 * included before the product source as in the 15R4A harness. */
#ifdef HOST_RT_HOOKS
#include "host_rt_hooks.inc"
#endif
/* host_created_fns / host_created_prio / host_created_n are file-scope
 * statics declared above (visible to the included usb_link.c too). */
extern bool s_host_blocking_enabled;
#include "usb_link.c"

/* 15R4B-3 host-only: the product's STOP reply path stamps (host_reply_stamp
 * called by usb_link.c under HOST_RT_HOOKS at its handler and apply points)
 * are recorded into the harness chain ring as kind 1 a 8 (reply reached the
 * product stop handler) and kind 1 a 15 (reply accepted/applied into the
 * stop context). */
void host_reply_stamp(int id, int arg)
{
#if FINDER_SIM_STOP_ENABLED
    if (id == 1) host_chain_add(1, 8, arg);
    else if (id == 2) host_chain_add(1, 15, arg);
#else
    (void)id; (void)arg;
#endif
}
/* 15R4B-3 host-only: C-side test inputs derived from the product's own
 * pending STOP context (read-only accessors).  The default (non-SIM)
 * product build has no STOP context object: the accessors report an
 * empty context there. */
#if FINDER_SIM_STOP_ENABLED
uint32_t host_chain_stop_ctx_seq(void)
{
    return s_stop_ctx.active ? (uint32_t)s_stop_ctx.seq : 0u;
}
uint32_t host_chain_stop_ctx_gen(void)
{
    return s_stop_ctx.active ? (uint32_t)s_stop_ctx.generation : 0u;
}
const char *host_chain_stop_ctx_field(int which)
{
    if (!s_stop_ctx.active) return "";
    if (which == 0) return s_stop_ctx.stop_id;
    if (which == 1) return s_stop_ctx.device_id;
    return s_stop_ctx.session_id;
}
uint32_t host_chain_stop_ctx_link_generation(void)
{
    return s_stop_ctx.active ? (uint32_t)s_stop_ctx.link_generation : 0u;
}
#else
uint32_t host_chain_stop_ctx_seq(void) { return 0u; }
uint32_t host_chain_stop_ctx_gen(void) { return 0u; }
const char *host_chain_stop_ctx_field(int which) { (void)which; return ""; }
uint32_t host_chain_stop_ctx_link_generation(void) { return 0u; }
#endif
/* 15R4A-1 host-only capacity commands (implemented under HOST_RT_HOOKS +
 * FINDER_SIM_STOP_ENABLED in the harness copy; never product code). */
#ifndef HOST_CAP_CMDS
#if FINDER_SIM_STOP_ENABLED
#define HOST_CAP_CMDS 1
#else
#define HOST_CAP_CMDS 0
#endif
#endif
/* Host reply-gate fixture (PHASE15R4A_GATE_RESP): usb_link_request calls
 * host_gate_resp_wait(s_resp_sem, timeout, &timed_out) instead of the real
 * xSemaphoreTake when the harness is built with -DHOST_RT_HOOKS.
 *
 * With the gate enabled (env) and armed (GATEARM), the link task parks at
 * the firmware's reply wait in state 5 (held; the scheduler never picks
 * it).  The harness main thread then releases it with a directed
 * host_go window (the gate is one-shot per arm; the next arm re-polls):
 *   GATEWAKE    - the peer reply is already queued in the CDC IN queue and
 *                 the directed window polls RX until the real RX path gives
 *                 s_resp_sem; the firmware's own wait then takes it and the
 *                 firmware parses the reply.
 *   GATETIMEOUT - the reply wait elapsed with no reply: the firmware's wait
 *                 reports a timeout (no reply parsed).
 * Only hardware endpoints are faked; the queue, CRC/HMAC check, response
 * handler, s_resp_sem give and the capability decision are firmware code.
 * TEST-ONLY harness state; never part of the firmware build. */
static volatile int host_gate_en = 0;        /* env PHASE15R4A_GATE_RESP */
static volatile int host_gate_armed_v = 0;   /* GATEARM [0|1] */
static volatile int host_gate_mode = 0;      /* 1 = wake (reply queued), 2 = timeout */
static volatile host_task_t *host_gate_cur = NULL;   /* task held at the gate */
volatile host_task_t *host_gate_res_task = NULL;
static int host_gate_dbg = 0;                /* env PHASE15R4A_GATE_DBG: stderr trace */
static volatile int host_gate_entered = 0;
volatile int host_gate_done = 0;
static volatile int host_gate_calls = 0;
static volatile unsigned long host_gate_park_ticks = 0;
static volatile int host_gate_last_r = -1;   /* 1 = firmware wait got the semaphore */
static volatile int64_t host_gate_last_t = -1;
/* Model of the firmware's own wait: when the hold ends, the wait call
 * re-polls the semaphore (1 = count available immediately, 0 = the wait
 * ran to its full timeout).  1 = the held wait re-polls (single link task
 * timeout model); 0 = background/default evaluation of the waiting thread
 * (RX polling other threads keep running while it waits). */
static int host_gate_repoll = 1;
int host_gate_wait_entry = 0;
/* 15R4A-2 honesty counters (host-only observation):
 *   host_gate_gate_waiting - the task parked at the gate IS the firmware
 *     reply wait (usb_link_request -> s_resp_sem), not a stop_press semaphore
 *     try or any other take;
 *   host_stop_enter_started - press recorded STARTED (stop frame admitted);
 *   host_stop_enter_with_wait = 1 when that happened while reply_waiting;
 *   host_stop_task_entered - usb_link_stop_task entered the wait loop and is
 *     ready to take s_stop_sem (a stopped task cannot start a STOP). */
int host_gate_gate_waiting = 0;
long host_stop_enter_started = 0;
long host_stop_enter_with_wait = 0;
long host_stop_task_entered = 0;
long host_stop_wait_ticks_max = 0;
static void host_gate_enable(int on)
{
    host_gate_en = on;
    host_gate_gate_waiting = 0;
    host_stop_enter_started = 0;
    host_stop_enter_with_wait = 0;
    host_stop_task_entered = 0;
    host_stop_wait_ticks_max = 0;
    { extern long host_ordinary_resp_completed, host_ordinary_resp_with_pending;
      extern long host_stop_resp_applied, host_stop_route_hits;
      host_ordinary_resp_completed = 0; host_ordinary_resp_with_pending = 0;
      host_stop_resp_applied = 0; host_stop_route_hits = 0; }
    host_gate_armed_v = 0;
    host_gate_mode = 0;
    host_gate_cur = NULL;
    host_gate_res_task = NULL;
    host_gate_entered = 0;
    host_gate_done = 0;
    host_gate_calls = 0;
    host_gate_last_r = -1;
    host_gate_last_t = -1;
}
static int host_sem_count(SemaphoreHandle_t s)
{
    host_sem_t *h = (host_sem_t *)s;
    return h ? h->count : 0;
}
int host_gate_resp_wait(SemaphoreHandle_t s, TickType_t ticks, int *timed_out)
{
    host_task_t *t = host_cur_task;
    if (timed_out) *timed_out = 0;
    if (!host_gate_repoll) {
        /* Model B (default): the waiting thread simply calls the firmware's
         * ordinary semaphore take; other tasks keep polling RX while it
         * waits.  This is a scheduling argument, not a board timing. */
        if (t == NULL) return xSemaphoreTake(s, ticks) == pdTRUE ? 1 : 0;
        host_gate_wait_entry = 1;
        host_gate_gate_waiting = 1;
        int r = xSemaphoreTake(s, ticks) == pdTRUE ? 1 : 0;
        host_gate_gate_waiting = 0;
        host_gate_wait_entry = 0;
        host_gate_last_r = r;
        host_gate_last_t = host_now_ms();
        if (r == 0 && timed_out) *timed_out = 1;
        return r;
    }
    if (host_gate_done > 0 && t != NULL && t == host_gate_res_task) {
        host_gate_gate_waiting = 1;
        /* The firmware's own reply wait, reached by the call site after the
         * gate release.  In the firmware the same link task polls RX and
         * waits for the reply (usb_link_sim_cap_negotiate -> usb_link_request
         * inside link_task), so while it is parked here nothing consumes the
         * CDC IN queue: the wait runs to its 3000 ms timeout (GATETIMEOUT or
         * GATEWAKE with no consumer).  After the wait returns the link task
         * resumes its RX poll loop and the queued reply reaches the firmware
         * response handler.  GATETIMEOUT does not take the semaphore. */
        host_gate_last_r = 0;
        host_gate_last_t = host_now_ms() + (int64_t)((uint64_t)ticks * portTICK_PERIOD_MS);
        if (timed_out) *timed_out = 1;
        host_gate_gate_waiting = 0;
        return 0;
    }
    if (host_gate_done > 0) {
        /* Any other entry after the release (e.g. the next round's request
         * while the gate is still enabled): plain wait. */
        int r = xSemaphoreTake(s, ticks) == pdTRUE ? 1 : 0;
        host_gate_last_r = r;
        host_gate_last_t = host_now_ms();
        if (r == 0 && timed_out) *timed_out = 1;
        return r;
    }
    if (!host_gate_en || !host_gate_armed_v || t == NULL) {
        return xSemaphoreTake(s, ticks) == pdTRUE ? 1 : 0;
    }
    /* One-shot per arm: only the first reply wait after GATEARM parks. */
    host_gate_armed_v = 0;
    host_gate_calls++;
    host_gate_cur = t;
    host_gate_entered++;
    host_gate_park_ticks = (unsigned long)ticks;
    t->state = 5;                         /* held at the gate: the pump never picks it */
    t->wake_ms = (1LL << 50);
    host_gate_gate_waiting = 1;
    host_switch_to_scheduler(t);
    /* Resumed by GATEWAKE/GATETIMEOUT (directed host_go window). */
    host_gate_done++;
    host_gate_res_task = t;
    if (t->state != 3 && host_go_serial != t->go_serial) { t->go_serial = host_go_serial; host_in_run = 1; }
    /* Tell the call site to take the firmware's own wait again (the branch
     * above), so the reply wait really runs inside the directed window. */
    return 2;
}
int host_gate_give_kick(int on) { (void)on; return 0; }
bool s_host_blocking_enabled = false;   /* enabled by main() before the first task runs */

TickType_t host_dbg_take(SemaphoreHandle_t sh, TickType_t want, int dbg)
{
    printf("dbg_take enter sh=%p cur=%p\n", sh, (void*)host_cur_task); fflush(stdout);
    host_task_t *tt0 = host_cur_task;
    if (tt0 != NULL) printf("dbg cur state=%d wait_obj=%p wake=%lld\n", tt0->state, (void*)tt0->wait_obj, (long long)tt0->wake_ms); fflush(stdout);
    host_cur_task = tt0;
    TickType_t r = xSemaphoreTake(sh, want);
    if (dbg) { fprintf(stderr, "RFAFTER take task=%d r=%lu t=%lld\n", tt0 ? tt0->id : -1, (unsigned long)r, (long long)host_now_ms()); fflush(stderr); }
    if (dbg) { printf("host_dbg_take r=%lu\n", (unsigned long)r); fflush(stdout); }
    return r;
}
/* ---------------- TX stream + observation ---------------- */
/* 15R4A-2 host-only observation: call-site tags of frames written to the CDC
 * OUT ring by the challenge TX service (FIFO, consumed in TX order).  Never
 * part of the firmware build; no product decision reads them. */
static long host_tx_stream = 0;
char host_tx_tagv[8][24];
int host_tx_tag_head = 0, host_tx_tag_tail = 0;
void host_tx_note_tag(const char *tag)
{
    if ((host_tx_tag_head + 1) % 8 == host_tx_tag_tail) {
        host_tx_tag_tail = (host_tx_tag_tail + 1) % 8;
    }
    snprintf(host_tx_tagv[host_tx_tag_head], sizeof(host_tx_tagv[0]), "%s", tag ? tag : "-");
    host_tx_tag_head = (host_tx_tag_head + 1) % 8;
}
static void tx_stream_flush(void)
{
    if (host_txlog_len == 0) {
        return;
    }
    size_t i = 0;
    while (i < host_txlog_len) {
        size_t start = i;
        while (i < host_txlog_len && host_txlog[i] != 0) i++;
        size_t enc = i - start;
        unsigned type = 0, seq = 0, flags = 0;
        if (enc >= 1) {
            static uint8_t dec[8192];
            size_t dl = sizeof(dec);
            if (cobs_decode(host_txlog + start, enc, dec, &dl) == 0 && dl >= 4) {
                type = dec[0];
                seq = (unsigned)dec[1] | ((unsigned)dec[2] << 8);
                flags = dec[3];
            }
        }
        while (i < host_txlog_len && host_txlog[i] == 0) i++;
        size_t framelen = i - start;
        /* metadata only; verbatim bytes are kept in the CDC OUT ring */
        if (host_tx_tag_tail != host_tx_tag_head) {
            printf("TX %ld %u %u %u %zu t=%lld tag=%s [%s]\n", host_tx_stream++, type, seq, flags, framelen, (long long)host_now_ms(), host_tx_tagv[host_tx_tag_tail], host_line);
            host_tx_tag_tail = (host_tx_tag_tail + 1) % 8;
        } else {
            printf("TX %ld %u %u %u %zu t=%lld tag=- [%s]\n", host_tx_stream++, type, seq, flags, framelen, (long long)host_now_ms(), host_line);
        }
    }
    fflush(stdout);
    host_txlog_len = 0;
}
#define HOST_ECHO_CAP 65536
static uint8_t host_echo_buf[2][HOST_ECHO_CAP];
static size_t host_echo_len[2];
static int host_echo_rr = 0;
void host_echo_shadow_add(const void *payload, size_t len)
{
    int idx = host_echo_rr % 2;
    host_echo_rr++;
    host_echo_len[idx] = len <= HOST_ECHO_CAP ? len : HOST_ECHO_CAP;
    memcpy(host_echo_buf[idx], payload, host_echo_len[idx]);
    if (host_debug_rt) fprintf(stderr, "ECHOADD idx=%d len=%zu\n", idx, len);
}
void host_rx_frame_hook(const uint8_t *payload, size_t len)
{
    if (host_debug_rt) {
        unsigned t = len > 3 ? payload[0] : 0;
        unsigned sq = len > 3 ? (unsigned)payload[1] | ((unsigned)payload[2] << 8) : 0;
        unsigned fl = len > 3 ? payload[3] : 0;
        fprintf(stderr, "RTDBG rxframe len=%zu type=%u seq=%u flags=%u t=%lld\n", len, t, sq, fl, (long long)host_now_ms());
        fflush(stderr);
    }
}
/* Called from the harness copy of usb_link.c right after a frame was fully
 * written to the CDC endpoint (before tx_release). */
int host_tx_delay_ms = 0;          /* if set: pause (virtual time) after a frame was sent */
long host_delay_ms_beacons = 0;    /* rx_poll beacon ticks during the last delay */
void host_tx_frame_hook(void)
{
#if FINDER_SIM_STOP_ENABLED
    /* Timed fixture: a USB peer usually answers some milliseconds after the
     * frame leaves the device.  With PHASE15R4A_TXDELAY_MS the harness pauses
     * the sending task here so the peer reply can be queued in the device
     * CDC IN buffer while the request is still pending (peer contact). */
    if (host_tx_delay_ms > 0 && host_cur_task != NULL) {
        /* Virtual peer latency: the sender is parked for delay ms; the
         * beacon also records how often RX polling ran on OTHER tasks
         * during that window (virtual-clock model, not a board measurement). */
        host_delay_ms_beacons = 0;
        host_internal_delay(host_tx_delay_ms);
    }
    fprintf(stderr, "_TXDONE %lu %d %d %d %s %s\n",
            (unsigned long)usb_link_link_generation(),
            (int)usb_link_stop_available(), (int)usb_link_stop_active(),
            (int)s_stop_ctx.state, s_stop_ctx.active ? "sent" : "nosend",
            s_stop_ctx.reason[0] ? s_stop_ctx.reason : "-");
    fflush(stderr);
#endif
}

/* Host-only observation: send_frame_ex calls this after writing a frame.
 * No product decision reads it. */
void host_tx_note_tag(const char *tag);
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
extern host_cap_obs_t host_cap_obs;
#endif
static volatile int host_cap_tx_fail_armed = 0;
static int host_cap_tx_fail_pending = 0;   /* set by the main loop when s_tx_lock is free */
void host_exec_hook(int cap_tx, const char *kind)
{
    static int cm = -1, pri = -1;
    if (cm < 0) {
        const char *e1 = getenv("PHASE15R4A_FAIL_CAP_TX"), *e2 = getenv("PHASE15R4A_FAIL_PRI_TX");
        cm = e1 ? atoi(e1) : 0;
        pri = e2 ? atoi(e2) : -1;
    }
    if (cap_tx) {
        extern int host_capdbg;
        if (host_capdbg) { fprintf(stderr, "CAPDBG txservice call t=%lld kind=%s\n", (long long)host_now_ms(), kind ? kind : "-"); fflush(stderr); }
        host_tx_note_tag(kind ? kind : "cap");
        if (cm > 0) {
            /* PHASE15R4A_FAIL_CAP_TX=N: the Nth challenge TX service call
             * (host_exec_hook is invoked by usb_link_sim_cap_tx_service before
             * its single send_frame_ex attempt) fails: send_frame_ex's bounded
             * TX-bus attempt reports FINDER_TX_ERR_TIMEOUT, nothing is written
             * on the wire and the try finishes with BACKOFF. */
            cm--;
            if (cm == 0) {
                host_cap_tx_fail_armed = 1;
                host_cap_obs.fail_next_cap_tx = 1;
            }
        }
    } else if (pri && kind && strcmp(kind, "stop") == 0 && s_tx_lock != NULL) {
        /* fault injection: frame the bus so the next TX attempt fails */
        xSemaphoreTake(s_tx_lock, portMAX_DELAY);
    }
}

/* host-only (15R4A-2): auth-fault injection, consumed once at the link-task
 * idle hook (mirror calls host_link_idle_hook() after the negotiation tick). */
static volatile int host_cap_auth_fail_armed = 0;
#if FINDER_SIM_STOP_ENABLED
extern void host_link_sim_inject_auth_fail(void);
#endif
void host_link_idle_hook(void)
{
    if (host_cap_auth_fail_armed) {
        host_cap_auth_fail_armed = 0;
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
        host_link_sim_inject_auth_fail();
#endif
    }
}
/* host-only (15R4A-2): a priority (STOP) writer entered its TX wait while
 * the lock may be held by another writer (a half-written frame): the STOP
 * is deferred behind that frame, it never interleaves. */
static volatile int host_cap_pri_lock_busy = 0;
void host_tx_lock_busy_hook(int priority)
{
    if (priority) host_cap_pri_lock_busy = 1;
}
/* ---- 15R4A-3 host-only STOP-chain plan (LINKED tests: variants 'chain'/'chainwait') ----
 * The host virtual time only moves between task dispatches; while the main
 * loop advances the clock from one host_go() window to the next, no firmware
 * task runs.  At that exact boundary the main loop calls host_chain_service():
 * it runs ONLY the plan hook of the next expected step (the test arms a
 * window per step), and records the time.  The C side is a passive observer;
 * the Python acceptance evaluator judges ordering, counts and latencies from
 * the single shared log.  Never compiled into the firmware. */
#define HOST_CHAIN_LOG_CAP 16384
typedef struct { int kind; int a; int b; int64_t t_us; } host_chain_entry_t;
static host_chain_entry_t host_chain_log[HOST_CHAIN_LOG_CAP];
int host_chain_log_n = 0;
void host_chain_reset(void) { host_chain_log_n = 0; }
static void host_chain_add(int kind, int a, int b)
{
    if (host_chain_log_n < HOST_CHAIN_LOG_CAP) {
        host_chain_entry_t *e = &host_chain_log[host_chain_log_n++];
        e->kind = kind; e->a = a; e->b = b; e->t_us = host_now_us();
    }
}
void host_chain_add_ev(int kind, int a, int b) { host_chain_add(kind, a, b); }
/* HOOKLOG: chronological view for staging ONLY (hook entry/return), never a
 * latency or interleaving proof.  Records hook code + phase + host time. */
static int host_hooklog[4096][3];
static int host_hooklog_n = 0;
static void host_hooklog_add(int code, int k)
{
    if (host_hooklog_n < 4096) {
        host_hooklog[host_hooklog_n][0] = code;
        host_hooklog[host_hooklog_n][1] = k;
        host_hooklog[host_hooklog_n][2] = (int)host_now_us();
        host_hooklog_n++;
    }
}
static int host_chain_step_id(const char *step);
static void host_step_hook_impl(const char *step, const char *phase)
{
    int id = host_chain_step_id(step);
    int k = 0;
    if (phase != NULL && (strcmp(phase, "leave") == 0 || strcmp(phase, "release") == 0 || strcmp(phase, "lock_ok") == 0)) k = 1;
    host_hooklog_add(id, k);
}
void host_chain_mark(void)
{
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
    host_chain_add(5, 0, 0);
#endif
}
/* phase step rule: host_chain_step("resp_complete","enter") notes the
 * ordinary reply completion point; the hook name is carried as a small id. */
static int host_chain_step_id(const char *step)
{
    if (step == NULL) return 0;
    if (strcmp(step, "resp_complete") == 0) return 1;
    if (strcmp(step, "tx_prio") == 0) return 2;
    if (strcmp(step, "tx_prio_release") == 0) return 3;
    if (strcmp(step, "tx_ord_lock") == 0) return 4;
    if (strcmp(step, "tx_ord_release") == 0) return 5;
    if (strcmp(step, "tx_cap_lock") == 0) return 6;
    if (strcmp(step, "tx_cap_release") == 0) return 7;
    if (strcmp(step, "resp_rx") == 0) return 8;
    if (strcmp(step, "link_hello") == 0) return 9;
    return 10;
}
static void host_chain_dump(void)
{
    printf("CHAINLOG n=%d\n", host_chain_log_n);
    for (int i = 0; i < host_chain_log_n; i++) {
        host_chain_entry_t *e = &host_chain_log[i];
        printf("CH %d %d %d %lld\n", e->kind, e->a, e->b, (long long)e->t_us);
    }
    printf("CHAINEND\n");
    fflush(stdout);
}
void host_chain_event(int id, int arg)
{
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
    host_chain_add(0, id, arg);
#else
    (void)id; (void)arg;
#endif
}
void host_chain_step(const char *step, const char *phase)
{
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
    int id = host_chain_step_id(step);
    int k = 0;
    if (phase != NULL && strcmp(phase, "leave") == 0) k = 1;
    else if (phase != NULL && strcmp(phase, "release") == 0) k = 1;
    else if (phase != NULL && strcmp(phase, "lock_ok") == 0) k = 1;
    host_chain_add(1, id, k);
    if (host_cap_obs.step_hook != NULL) host_cap_obs.step_hook(step, phase);
    (void)id; (void)k;
#else
    (void)step; (void)phase;
#endif
}
void host_tx_priority_wait_hook(void)
{
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
    host_chain_add(3, 0, 0);
#endif
}
void host_tx_service_try_hook(void)
{
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
    host_chain_add(4, 0, 0);
#endif
}
/* 15R4A-3 host-only: a STOP frame was completely written (send_frame_ex
 * returned FINDER_TX_OK for the STOP worker).  a = task id, b = seq. */
void host_tx_stop_sent_hook(int task_id, int seq)
{
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
    host_chain_add(7, seq, task_id);
#else
    (void)task_id; (void)seq;
#endif
}
/* 15R4A-3 host-only: the instant a waiter was given (or acquired) the TX bus
 * lock inside xSemaphoreTake, with the waiter's task id (0 = no task running).
 * Split so the Python trace can stamp tx_prio_leave / tx_ord_lock /
 * tx_cap_lock exactly where the lock changed hands. */
void host_tx_lock_acquired_hook(int task_id, int kind)
{
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
    host_chain_add(6, kind, task_id);
#else
    (void)task_id; (void)kind;
#endif
}
/* forward decl (15R4A-2 host-only) */
void host_note_stop_sem(SemaphoreHandle_t sem);
/* host-only: parameters of the last STOP press (fictitious test ids only) */
static char host_stop_id_last[64];
static char host_stop_dev_last[80];
static char host_stop_key_last[80];
static uint32_t host_stop_gen_last = 0;
static unsigned host_stop_seq_last = 0;
static int host_stop_params_n = 0;
void host_stop_note_params(const char *id, const char *dev, uint32_t gen, uint16_t seq, const char *key)
{
    snprintf(host_stop_id_last, sizeof(host_stop_id_last), "%s", id ? id : "");
    snprintf(host_stop_dev_last, sizeof(host_stop_dev_last), "%s", dev ? dev : "");
    snprintf(host_stop_key_last, sizeof(host_stop_key_last), "%s", key ? key : "");
    host_stop_gen_last = gen;
    host_stop_seq_last = seq;
    host_stop_params_n++;
}
static void host_pump_blocking_task(void);
static void host_pump_blocking_task_tagged(host_task_t *bt);
static void host_stop_block_pump(host_task_t *bt, TickType_t want);
static host_task_t *host_pick_ready(void);
static void host_run_one(host_task_t *ready);
static int64_t h_now_us_fwd(void);
/* ---------------- scheduler ---------------- */
/* 15R4B-3 host-only lock-holder fixture: the link task takes the state lock
 * (s_stop_lock) and parks on a host-only wake semaphore (xSemaphoreTake
 * inside the firmware's own usb_link_sim_cap_on_resp); LOCK_RUN advances
 * virtual time in windows in which the holder stays parked; LOCK_RELEASE
 * gives the wake semaphore and the holder releases the lock.  Never
 * compiled into firmware; used only to cross the reply deadline while the
 * lock is held. */
static SemaphoreHandle_t host_lock_wake = NULL;
static int host_lock_hold(uint32_t hold_ms);
static void host_lock_release(void);
static void host_lock_run(long amount);
static void host_go(host_task_t *t);

/* One host thread drives both firmware tasks (link_task prio 6, stop worker
 * prio 7) with setjmp-based per-task contexts.  Ready tasks are dispatched
 * in priority order (preemptive priority; a task keeps the CPU until it
 * blocks/delays/yields).  Virtual time advances only when no task is ready,
 * straight to the nearest wake-up (or to the requested deadline). */
static host_task_t *host_running = NULL;
/* Binary semaphores as pthread mutex+cond (no <semaphore.h>: its macOS
 * declarations are unavailable under this TU). */
typedef struct { pthread_mutex_t mu; pthread_cond_t cv; int count; } host_bsem_t;
static host_bsem_t host_sched_sem;       /* task -> scheduler: park handback */
static host_bsem_t host_resume_sem;      /* scheduler -> task: running again (after park) */
static int host_sched_sem_inited = 0;
static void host_bsem_init(host_bsem_t *b) { pthread_mutex_init(&b->mu, NULL); pthread_cond_init(&b->cv, NULL); b->count = 0; }
static void host_sched_sem_init(void) { if (!host_sched_sem_inited) { host_bsem_init(&host_sched_sem); host_bsem_init(&host_resume_sem); host_sched_sem_inited = 1; } }
static void host_sched_sem_post(void) { host_sched_sem_init(); pthread_mutex_lock(&host_sched_sem.mu); host_sched_sem.count++; pthread_cond_signal(&host_sched_sem.cv); pthread_mutex_unlock(&host_sched_sem.mu); }
static void host_sched_sem_wait(void) { host_sched_sem_init(); pthread_mutex_lock(&host_sched_sem.mu); while (host_sched_sem.count == 0) pthread_cond_wait(&host_sched_sem.cv, &host_sched_sem.mu); host_sched_sem.count--; pthread_mutex_unlock(&host_sched_sem.mu); }
static int host_sched_sem_try(host_bsem_t *b) { int ok = 0; pthread_mutex_lock(&b->mu); if (b->count > 0) { b->count--; ok = 1; } pthread_mutex_unlock(&b->mu); return ok; }
static void host_sched_sem_drain(void) { host_sched_sem_init(); while (host_sched_sem_try(&host_sched_sem)) {} while (host_sched_sem_try(&host_resume_sem)) {} }
static void host_resume_post(void) { host_sched_sem_init(); pthread_mutex_lock(&host_resume_sem.mu); host_resume_sem.count++; pthread_cond_signal(&host_resume_sem.cv); pthread_mutex_unlock(&host_resume_sem.mu); }
static void host_resume_wait(void) { host_sched_sem_init(); pthread_mutex_lock(&host_resume_sem.mu); while (host_resume_sem.count == 0) pthread_cond_wait(&host_resume_sem.cv, &host_resume_sem.mu); host_resume_sem.count--; pthread_mutex_unlock(&host_resume_sem.mu); }
static void *host_task_main(void *arg)
{
    host_task_t *t = (host_task_t *)arg;
    host_sched_sem_init();
    /* Park until targeted (unlocked). */
    pthread_mutex_lock(&t->park_mu);
    while (!t->park_go) pthread_cond_wait(&t->park_cv, &t->park_mu);
    t->park_go = 0;
    t->go_serial = host_go_serial;
    pthread_mutex_unlock(&t->park_mu);
    host_in_run = 1;
    if (host_dbg_sched) { fprintf(stderr, "RFTASK id=%d enter t=%lld\n", t->id, (long long)host_now_ms()); fflush(stderr); }
    t->fn(NULL);
    t->state = 3;
    host_sched_sem_post();
    return NULL;
}
static void host_join_one_task(host_task_t *t);
static void host_wake_task(host_task_t *t);
static void host_go(host_task_t *t)
{
    host_cur_task = t;
    host_running = t;
    if (host_stop_serve_yield && t->prio >= 7) { host_stop_serve_yield = 0; host_stop_serve_active = 1; host_force_worker_run = 1; }
    /* Handback semaphore must be zero before we start the next run: drain
     * only what is stale (none expected), then wait for the next handback. */
    host_sched_sem_drain();
    if (host_dbg_sched) { fprintf(stderr, "RFGO id=%d t=%lld state=%d\n", t->id, (long long)host_now_ms(), t->state); fflush(stderr); }
    t->started = 1;
    host_resume_post();
    host_wake_task(t);
    host_go_serial++;
    host_sched_sem_wait();                  /* handback posted once the task parked */
    host_in_run = 0;
    int dead = t->state == 3;
    host_stop_serve_active = 0;
    host_force_worker_run = 0;
    host_running = NULL;
    host_cur_task = NULL;
#ifdef DBG_SB
    if (host_cur_task != NULL) fprintf(stderr, "STILL cur\n");
#endif
    if (dead) host_join_one_task(t);
}
static void host_join_one_task(host_task_t *t);
static void host_wake_task(host_task_t *t);
static void host_resume_post(void);
static void host_sched_sem_drain(void);
/* 15R4A-2 host-only: the STOP worker semaphore is the 8th semaphore created
 * by usb_link_start(); remember it so STOP_BLOCK can park the worker in a
 * long bounded wait (STOP request already delivered to it) while it serves
 * the challenge TX between bounded waits. */
static int host_seen_give = 0;
static int host_sem_create_n = 0, host_sem_used[64];
void host_note_stop_sem(SemaphoreHandle_t sem)
{
    /* the FIRST note is s_stop_sem (the STOP queue binary semaphore, created
     * right after s_stop_lock).  Remember exactly that one: the fixture
     * (STOP_BLOCK / STOP_UNBLOCK) gives/observes the STOP queue semaphore. */
    int idx = (host_sem_next - 1 + 64) % 64;
    if (host_debug_rt == 7) { fprintf(stderr, "RTNOTESTOP sem=%p idx=%d host_sem_next=%d note_n=%d\n", (void*)sem, idx, host_sem_next, host_sem_create_n); fflush(stderr); }
    if (host_sem_create_n == 0) {
        /* the caller's handle IS the host_sem_t* (static creation returns
         * &host_sems[host_sem_next % 64] before the increment) */
        host_stop_sem_v = (host_sem_t *)sem;
    }
    host_sem_create_n++;
}
void host_dump_task_waits(void)
{
    for (int i = 0; i < host_task_count; i++) {
        fprintf(stderr, "TW id=%d state=%d obj=%p info=%lu\n", host_tasks[i].id, host_tasks[i].state, (void*)host_tasks[i].wait_obj, (unsigned long)host_tasks[i].wait_info);
    }
}
void *host_sem_handle_get(void) { return (void *)host_stop_sem_v; }
SemaphoreHandle_t host_stop_done_handle(void)
{
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
    extern host_cap_obs_t host_cap_obs;
    (void)host_cap_obs;
    { extern SemaphoreHandle_t host_stop_done_sem_get(void); return host_stop_done_sem_get(); }
#else
    return NULL;
#endif
}
int host_cur_task_id(void) { return host_cur_task ? host_cur_task->id : 0; }
/* pair hook (variant 3): the harness login helper drives usb_link_stop_press
 * with the real C press logic on the chip (never a STOP-frame injection):
 * called only from the CHAINOK command handler with no task running. */
/* ---- 15R4A-3 simulated touch + C hit judgement (host-only) ---- */
static finder_stop_interact_t host_touch_in;
static finder_stop_touch_state_t host_touch_state;
static finder_stop_touch_result_t host_touch_res;
/* hit_log: one entry per gated touch update (trigger, inside_count, count) */
static int host_touch_log[256][3];
static int host_touch_log_n = 0;
int host_touch_ctx_setup(int gen)
{
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
    memset(&host_touch_in, 0, sizeof(host_touch_in));
    memset(&host_touch_state, 0, sizeof(host_touch_state));
    memset(&host_touch_res, 0, sizeof(host_touch_res));
    host_touch_log_n = 0;
    host_touch_in.screen_on = true;
    host_touch_in.wake_settled = true;
    host_touch_in.control_ready = true;
    host_touch_in.occluded = false;
    host_touch_in.available = true;
    {
        /* product availability (same read as stop_ui_refresh) */
        bool avail = false;
#if FINDER_SIM_STOP_ENABLED
        { extern bool usb_link_stop_available(void); avail = usb_link_stop_available(); }
#endif
        host_touch_in.available = avail;
    }
    host_touch_in.in_flight = false;
    host_touch_in.state = FINDER_STOP_IDLE;
    host_touch_in.x = FINDER_STOP_BTN_X;
    host_touch_in.y = FINDER_STOP_BTN_Y;
    host_touch_in.w = FINDER_STOP_BTN_W;
    host_touch_in.h = FINDER_STOP_BTN_H;
    (void)gen;
    return 1;
#else
    (void)gen;
    return 0;
#endif
}
int host_touch_sample(int count, int x, int y)
{
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
    int xs[1], ys[1];
    host_chain_add(0, 1, host_cur_task ? host_cur_task->id : 0);
    if (count > 0) { xs[0] = x; ys[0] = y; }
    finder_stop_touch_update_gated(&host_touch_state, &host_touch_in,
                                   count > 0 ? 1 : 0, xs, ys, &host_touch_res);
    if (host_touch_log_n < 256) {
        host_touch_log[host_touch_log_n][0] = host_touch_res.trigger ? 1 : 0;
        host_touch_log[host_touch_log_n][1] = host_touch_res.inside_count;
        host_touch_log[host_touch_log_n][2] = host_touch_res.count;
        host_touch_log_n++;
    }
    host_chain_add(0, 2, host_touch_res.inside_count * 10 + (host_touch_res.trigger ? 1 : 0));
    if (host_touch_res.trigger) {
        int r = host_chain_press_now();
        /* registered: the current page now shows the in-flight view exactly
         * like stop_ui_refresh() builds g_stop_in from usb_link_stop_status()
         * before the next hit test. */
        { usb_link_stop_status_t st_now;
          usb_link_stop_status(&st_now);
          host_touch_in.in_flight = st_now.active;
          host_touch_in.state = st_now.state; }
        host_chain_add(0, 5, r ? 1 : 0);
        return r;
    }
    /* contact without trigger: the button state must follow the real C
     * view evaluation of the current link state (pending -> in flight). */
    { usb_link_stop_status_t st;
      usb_link_stop_status(&st);
      /* idempotent product status read: never re-gives s_stop_done_sem for a
       * request that already got its reply. */
      host_touch_in.in_flight = st.active;
      host_touch_in.state = st.state; }
    return 0;
#else
    (void)count; (void)x; (void)y;
    return 0;
#endif
}
int host_chain_press_now(void)
{
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
    return (int)usb_link_stop_press();
#else
    return 0;
#endif
}
int host_seen_give_ext(void) { return host_seen_give; }
void host_clear_give_ext(void) { host_seen_give = 0; }
void host_sem_handle_set(void *h, int count)
{
    if (h == NULL) return;
    host_sem_t *sh = (host_sem_t *)h;
    /* host-only: drop any parked wait on the STOP sem (wake it as given) and
     * force the binary count (0 = consumed by the parked worker, 1 = a give) */
    while (sh->nwaiters > 0) {
        host_task_t *tt = sh->waiters[0];
        sh->nwaiters--;
        tt->wait_obj = NULL;
        tt->state = 0;
        tt->real_wait_woken = 1;
    }
    sh->count = count;
}
static host_task_t *host_pump_task_g = NULL;
static host_task_t *host_stop_block_pump_tag_g = NULL;
static TickType_t host_stop_block_ticks_g = 0;
static host_task_t *host_stop_block_worker = NULL;
static int64_t host_stop_block_deadline = 0;
static int host_stop_block_debug = 0;
static void host_pump_blocking_task_tagged(host_task_t *bt)
{
    host_pump_task_g = bt;
    host_pump_blocking_task();
    host_pump_task_g = NULL;
}
static void host_stop_block_pump(host_task_t *bt, TickType_t want)
{
    /* the worker is already inside its long bounded wait in host state:
     * keep it parked and run the RX task's poll loop for the wait window
     * (STOP_BLOCK / STOP_RUN drive the windows). */
    host_stop_block_pump_tag_g = bt;
    host_stop_block_ticks_g = want;
    host_pump_blocking_task();
    host_stop_block_pump_tag_g = NULL;
}
static void host_pump_blocking_task(void)
{
    host_task_t *sw = host_pump_task_g ? host_pump_task_g : host_stop_block_pump_tag_g;
    /* host-only: mark the STOP worker parked in its long bounded wait (the
     * STOP_BLOCK fixture window).  The wait ends when its deadline is reached
     * (the pump advances the clock to the nearest wake-up) or STOP_UNBLOCK. */
    if (host_stop_block_pump_tag_g != NULL && sw != NULL) {
        sw->state = 1;   /* genuine blocked finite wait (the long bounded wait) */
        sw->wait_obj = (host_sem_t *)host_stop_sem_v;   /* non-NULL = still blocked */
        sw->wake_ms = host_now_ms() + (int64_t)((uint64_t)host_stop_block_ticks_g * portTICK_PERIOD_MS);
        sw->task_waits_rx = 0;
        sw->real_wait_armed = 1;
        sw->real_wait_woken = 0;
    }
    host_cur_task = sw;
#ifdef DBG_SB
    if (sw != NULL) fprintf(stderr, "PUMP sw id=%d state=%d wait_obj=%p prio=%d tasks=%d\n", sw->id, sw->state, (void*)sw->wait_obj, sw->prio, host_task_count);
#endif
    /* host-only: the long bounded wait ("STOP deadline" of the fixture)
     * spans main-loop RUNMS windows until it elapses or the worker is given
     * the STOP semaphore. */
    if (host_stop_block_pump_tag_g != NULL) {
        host_stop_block_worker = sw;
        host_stop_block_deadline = host_now_ms() + (int64_t)host_stop_block_ticks_g;
        if (host_stop_block_debug) fprintf(stderr, "SBW set worker=%p deadline=%lld t=%lld\n", (void*)sw, (long long)host_stop_block_deadline, (long long)host_now_ms());
    }
    if (host_stop_block_debug) fprintf(stderr, "SBW pump t=%lld worker=%p state=%d deadline=%lld tag=%p\n", (long long)host_now_ms(), (void*)host_stop_block_worker, host_stop_block_worker ? host_stop_block_worker->state : -1, (long long)host_stop_block_deadline, (void*)host_stop_block_pump_tag_g);
    if (host_stop_block_worker != NULL) {
        if (host_stop_block_worker->state == 3 || host_stop_block_worker->wait_obj == NULL) {
            host_stop_block_worker = NULL; host_stop_block_deadline = 0;
        } else if (host_stop_block_deadline > 0 && (host_stop_block_worker->state == 1 || host_stop_block_worker->state == 2)) {
            host_stop_block_worker->state = 1;
            host_stop_block_worker->wake_ms = host_stop_block_deadline;
        }
    }
    host_sem_t *sw_waited = (sw != NULL) ? (host_sem_t *)sw->wait_obj : NULL;
    (void)host_stop_sem_v;
    host_cur_task = NULL;
    host_in_pump = 1;
    host_restore_outside = 1;   /* device-side RX stub: an empty read does not time out a task */
    /* host-only scheduling model: while the STOP worker is inside its long
     * bounded wait the CPU is idle for it, so the link (RX) task runs its
     * poll loop as in the real firmware.  The worker is resumed only after
     * the wait elapses / is given. */
    for (int i = 0; i < host_task_count; i++) {
        host_task_t *tt = &host_tasks[i];
#ifdef DBG_SB
        fprintf(stderr, "PUMP pre i=%d id=%d state=%d wake=%lld rx=%d\n", i, tt->id, tt->state, (long long)tt->wake_ms, tt->task_waits_rx);
#endif
        if (&host_tasks[i] != sw && tt->state == 2 && tt->task_waits_rx) tt->state = 0;
    }
#ifdef DBG_SB
    fprintf(stderr, "PUMP enter sw=%p\n", (void*)sw);
#endif
    /* queued CDC IN bytes: release idle pollers (same rule as the main loop) */
    for (int i = 0; i < host_task_count; i++) {
        host_task_t *tt = &host_tasks[i];
        if (tt->state == 2 && tt->task_waits_rx && rq_count() > 0) tt->state = 0;
    }
    for (int iter = 0; iter < 256; iter++) {
        host_task_t *rdy = host_pick_ready();
#ifdef DBG_SB
        if (iter < 8) { host_task_t *pk = rdy; fprintf(stderr, "PUMP iter=%d id=%d t=%lld st2=%d\n", iter, pk ? pk->id : -1, (long long)host_now_ms(), pk ? pk->state : -1); }
#endif
        if (rdy != NULL) { if (rdy == sw && host_stop_block_pump_tag_g != NULL) host_seen_give = 1; host_run_one(rdy); continue; }
        /* host-only: the other tasks are only waiting on their poll delay (the
         * peer is quiet); run the poller for the whole window in 1 ms steps so
         * a pending cooperative give (s_cap_tx_wake_sem) is seen promptly.  A
         * task resumed from a blocking wait keeps its state (host_wake) and is
         * NOT force-woken by this step. */
        for (int i = 0; i < host_task_count; i++) {
            host_task_t *tt = &host_tasks[i];
            if (tt->state == 2 && tt->wake_ms >= 0 && tt->wake_ms <= host_now_ms() + 1) tt->state = 0;
        }
        /* any task parked on a semaphore (state 1) is a blocked-wait task in
         * the real firmware: only a give can wake it.  host_wait is taken
         * for a long bounded wait; the pump's wait window advances the clock
         * to the smallest of its own step, the nearest delay wake and the
         * parked wait's deadline. */
        {
            int64_t step_until = host_now_ms() + 1;
            for (int i = 0; i < host_task_count; i++) {
                host_task_t *tt = &host_tasks[i];
                if (tt->state == 1 && tt->wake_ms >= 0 && tt->wake_ms <= step_until) step_until = tt->wake_ms;
            }
            if (step_until > host_now_ms()) h_now_us_ = step_until * 1000;
            for (int i = 0; i < host_task_count; i++) {
                host_task_t *tt = &host_tasks[i];
                if (tt->state == 2 && tt->wake_ms >= 0 && tt->wake_ms <= host_now_ms()) tt->state = 0;
                if (tt->state == 1 && tt->wake_ms >= 0 && tt->wake_ms <= host_now_ms()) {
                    host_wake(tt);   /* bounded wait elapsed: pdFALSE */
                    host_seen_give = tt->real_wait_woken; (void)0;
                }
            }
        }
        if (host_pick_ready() == NULL) break;
        for (int i = 0; i < host_task_count; i++) {
            host_task_t *tt = &host_tasks[i];
            if (tt->state == 2 && tt->wake_ms >= 0 && tt->wake_ms <= host_now_ms()) tt->state = 0;
        }
        if (host_pick_ready() == NULL) break;
    }
    /* the long bounded wait elapsed inside this window?  Then the worker
     * resumes after the wait (pdFALSE): it serves any queued challenge TX at
     * once and re-parks on the STOP semaphore (20 ms idle poll) -- unless the
     * task already re-armed itself during the window. */
    if (host_stop_block_worker != NULL && host_stop_block_deadline > 0 &&
        host_now_ms() >= host_stop_block_deadline && host_stop_block_worker->state == 1) {
        host_task_t *w = host_stop_block_worker;
        host_stop_block_worker = NULL; host_stop_block_deadline = 0;
        w->state = 0; w->real_wait_woken = 0; w->task_waits_rx = 0;
    }
    tx_stream_flush();
#ifdef DBG_SB
    fprintf(stderr, "PUMP afterloop swstate=%d t=%lld\n", sw ? sw->state : -1, (long long)host_now_ms());
#endif
    host_in_pump = 0;
    host_restore_outside = 0;
    tx_stream_flush();
#ifdef DBG_SB
    fprintf(stderr, "PUMP done sw=%p state=%d t=%lld\n", (void*)sw, sw ? sw->state : -1, (long long)host_now_ms());
#endif
    host_cur_task = sw;
    int got = 0;
    if (sw != NULL && host_stop_block_pump_tag_g != NULL) {
        /* the worker's long bounded wait is still pending (state 1 with its
         * deadline) unless it was given / its deadline elapsed (state 0) */
        got = (sw->state == 0) ? 1 : 0;
    } else if (host_stop_block_pump_tag_g != NULL && sw == NULL) {
        got = 0;
    } else if (sw != NULL) {
        if (sw->state == 1 && sw_waited != NULL) {
            int still = 0;
            for (int i = 0; i < sw_waited->nwaiters; i++) if (sw_waited->waiters[i] == sw) { still = 1; break; }
            if (!still) { sw->state = 0; got = 1; }
        } else if (sw->state == 1) {
            sw->state = 0; got = 1;
        }
    }
    host_seen_give = got;
}
/* Host-only: apply the simulated capability-TX failure (PHASE15R4A_FAIL_CAP_TX)
 * when the main loop notices it and the TX bus lock is free; the next TX
 * attempt then fails on its bounded gate take. */
static void host_cap_tx_fault_poll(void)
{
#if FINDER_SIM_STOP_ENABLED
    if (host_cap_tx_fail_armed) {
        host_cap_tx_fail_armed = 0;
        host_cap_tx_fail_pending = 1;
    }
#endif
}
int host_cap_tx_fault_consume(int *out)
{
    (void)out;
    int p = host_cap_tx_fail_pending;
    host_cap_tx_fail_pending = 0;
    return p;
}
/* Host-only 15R4A-2 fixtures: a frame half written on the TX bus.  The
 * mirror calls host_cap_partial_done() right after the first half of the
 * frame was queued (writer still inside send_frame_ex holding s_tx_lock). */
static int host_caplock_taken = 0;
static void host_cap_partial_done(void)
{
    if (host_caplock_taken) host_cap_obs.tx_start_in_stop = 1;
    if (host_debug_rt == 7) { fprintf(stderr, "RTCAPPART done t=%lld writer=%d in_stop=%d\n", (long long)host_now_ms(), host_cap_obs.last_tx_writer, host_cap_obs.tx_start_in_stop); fflush(stderr); }
}
extern SemaphoreHandle_t host_tx_lock_handle(void);
void host_tx_lock_register(SemaphoreHandle_t h) { host_tx_lock_obj_chain = h; }
void host_stop_lock_register(SemaphoreHandle_t h) { host_sem_obj_stoplock = h; }
/* 15R4A-3 host-only: the stop lock was handed back (give) - the instant the
 * cross-thread status/registration window closes. */
static void host_stoplock_give_hook(void)
{
    /* 15R4B-3 lock-holder fixture (host-only).  s_stop_lock is a mutex
     * (count 1): the firmware gives it back at the end of each critical
     * section.  With the fixture armed (LOCK_HOLD, mode 1) the link task's
     * own release of the lock is NOT handed back: when the link task gives
     * the lock while it is between take and release (armed, or holding as
     * the fixture holder, mode 1/2), the give is swallowed (count stays 1,
     * the token stays with the link task), the link task is parked on the
     * fixture wake semaphore (state 1, wait_obj = fixture wake, wake_ms =
     * -1, added to that semaphore's waiter list) and removed from the
     * scheduler's ready set until LOCK_RELEASE gives the wake token.  The
     * caller then continues in the firmware exactly as after a successful
     * xSemaphoreGive (it returns pdTRUE).  Every later take of s_stop_lock
     * blocks inside the firmware's own xSemaphoreTake (count 0), including
     * the finite 5 ms capability-reply take and the portMAX_DELAY takes of
     * the reverse direction, until LOCK_RELEASE. */
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
    host_chain_add(9, 1, host_cur_task ? host_cur_task->id : 0);
#endif
}
void host_fx_backoff_hook(uint16_t seq) { (void)seq; }
void host_stop_sem_register(SemaphoreHandle_t h) { host_sem_obj_stop = h; }
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
/* 15R4A-3 harness-only: the observer hooks are defined in this file above
 * (host_tx_stop_sent_hook / host_tx_lock_acquired_hook); the real handles
 * come from the HOST_RT_HOOKS section of usb_link.c). */
#else
/* default-off (SIM_STOP unset) harness variant: the SIM-only patch section
 * that exports these handles is not compiled; provide null stubs so the
 * CHAINRESET registration stays linkable (never product code). */
SemaphoreHandle_t host_tx_lock_handle(void) { return NULL; }
SemaphoreHandle_t host_stop_sem_get_chain(void) { return NULL; }
SemaphoreHandle_t host_stop_lock_get_chain(void) { return NULL; }
#endif
/* 15R4A-3 host-only: the STOP semaphore changed state (taken by the STOP
 * worker or given) so the Python trace can see the STOP worker's admission
 * (ev 4) and the touch token give (ev 5). */
void host_sem_obj_stop_event_hook(int code, int task_id)
{
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
    host_chain_add(8, code, task_id);
#else
    (void)code; (void)task_id;
#endif
}
static int host_stop_waiters(void)
{
    if (host_sem_obj_stop == NULL) return -1;
    return ((host_sem_t *)host_sem_obj_stop)->nwaiters;
}
static int host_stop_permits(void)
{
    if (host_sem_obj_stop == NULL) return -1;
    return ((host_sem_t *)host_sem_obj_stop)->count;
}
int host_caplock_take(void)
{
#if FINDER_SIM_STOP_ENABLED
    /* fixture: hold the TX bus lock for the rest of this window (a foreign
     * writer stalled mid-frame); s_tx_lock is a mutex (count 1). */
    SemaphoreHandle_t h = host_tx_lock_handle();
    if (h == NULL) return 0;
    if (xSemaphoreTake(h, 0) != pdTRUE) return 0;
    host_caplock_taken = 1;
    return 1;
#else
    return 0;
#endif
}
int host_caplock_current(void) { return host_caplock_taken; }
static void host_wake_task(host_task_t *t)
{
    pthread_mutex_lock(&t->park_mu);
    t->park_go = 1;
    pthread_cond_signal(&t->park_cv);
    pthread_mutex_unlock(&t->park_mu);
}

static void host_park_holder_in_fixture(void)
{
    host_task_t *me = host_cur_task;
    host_sem_t *w = host_lock_wake_v;
    if (me == NULL || w == NULL) return;
    /* the lock is held by the link task (in the fixture's name) and stays
     * with it: a mutex give leaves the token with the giver */
    me->state = 1;
    me->wait_obj = (void *)w;
    me->wake_ms = -1;
    me->wait_ticks = portMAX_DELAY;
    me->task_waits_rx = 0;
    if (w->nwaiters < 8) w->waiters[w->nwaiters++] = me;
    host_lock_mode = 2;
    host_lock_park_hits++;
    host_lock_parked_ev++;
}

static int host_lock_hold(uint32_t hold_ms)
{
    (void)hold_ms;
    if (host_lock_mode != 0) return 0;
    /* the fixture wake is a host semaphore object in .bss (stable handle) */
    host_lock_wake = (SemaphoreHandle_t)&host_lock_wake_static_obj;
    memset(&host_lock_wake_static_obj, 0, sizeof(host_lock_wake_static_obj));
    host_lock_wake_static_obj.kind = 0;
    host_lock_wake_v = &host_lock_wake_static_obj;
    /* The LOCK_HOLD command runs on the harness main thread (no task is
     * running: host_cur_task == NULL).  The real link task is the first
     * spawned task (id 2, prio 6); the STOP worker is id 1 (prio 7).  Note
     * that RTAF/host code may reuse the id field of a task slot, so pick by
     * the task that actually runs the link loop: the lowest-prio started
     * task, else the first slot with id 2. */
    int li = -1;
    for (int i = 0; i < host_task_count; i++) {
        if (host_tasks[i].id == 2 && host_tasks[i].prio < 7) { li = i; break; }
    }
    if (li < 0) {
        for (int i = 0; i < host_task_count; i++) {
            if (host_tasks[i].id == 2) { li = i; break; }
        }
    }
    if (li < 0) return 0;
    host_lock_t2 = &host_tasks[li];
    {
        extern SemaphoreHandle_t host_stop_lock_get_chain(void);
        host_lock_sem = host_stop_lock_get_chain();
        if (host_lock_sem == NULL) return 0;
    }
    host_lock_arm_ms = host_now_ms();
    host_lock_mode = 1;
    return 1;
}

static void host_lock_release(void)
{
    if (host_lock_mode != 2 || host_lock_t2 == NULL || host_lock_wake_v == NULL) return;
    host_task_t *holder = host_lock_t2;
    host_sem_t *w = host_lock_wake_v;
    /* LOCK_RELEASE = xSemaphoreGive(fixture wake): wake the parked holder
     * through the semaphore's waiter list (the same path any give uses) */
    for (int i = 0; i < w->nwaiters; i++) {
        if (w->waiters[i] == holder) {
            w->waiters[i] = w->waiters[w->nwaiters - 1];
            w->nwaiters--;
            host_task_t *t = holder;
            t->wait_obj = NULL;
            t->state = 0;
            t->task_waits_rx = 0;
            break;
        }
    }
    host_lock_mode = 0;
    host_lock_release_pending = 1;
}

/* the virtual clock advances only while the link task holds s_stop_lock in
 * the fixture (parked or just released but not yet run) */
static void host_lock_run(long amount)
{
    int64_t end = host_now_ms() + amount;
    if (host_lock_mode != 2 && !(host_lock_mode == 0 && host_lock_release_pending)) return;
    if (host_lock_t2 == NULL) return;
    if (end > host_now_ms()) h_now_us_ = end * 1000;
}

/* true while the fixture holds s_stop_lock in the link task's name (parked,
 * or released by LOCK_RELEASE and not yet run again) */
static int host_lock_parked(void)
{
    if (host_lock_t2 == NULL) return 0;
    if (host_lock_mode == 2) return 1;
    if (host_lock_release_pending && host_lock_t2->state == 0) return 1;
    return 0;
}

/* host-only 15R4A-2: the moment a priority STOP frame was written while an
 * ordinary writer still owned the half frame (the writer's lock release in
 * the same virtual instant), the next host tick runs the preempted STOP
 * worker immediately - the priority preemption a real preemptive scheduler
 * (and the STOP worker waiting on s_tx_lock when it is released) performs.
 * The fixture sets wake_cap_worker, watches for the priority frame, then
 * arms host_cap_wake_worker_armed so host_pick_ready runs task 1 next. */
static int host_cap_wake_worker_armed = 0;
static host_task_t *host_pick_ready(void)
{
    if (host_cap_wake_worker_armed) {
        host_cap_wake_worker_armed = 0;
        for (int i = 0; i < host_task_count; i++) {
            host_task_t *t = &host_tasks[i];
            if (t->prio >= 7 && t->state == 0) return t;
        }
    }
    host_task_t *best = NULL;
    for (int i = 0; i < host_task_count; i++) {
        host_task_t *t = &host_tasks[i];
        if (t->state != 0) continue;
        /* only the task that actually parked in the hook is held back; the
         * armed (not yet parked) link task keeps polling RX so it can reach
         * the hook */
        if (host_lock_parked() && t == host_lock_t2 && host_lock_mode == 2) continue;
        if (best == NULL || t->prio > best->prio ||
            (t->prio == best->prio && !t->started && best->started) ||
            (t->prio == best->prio && t->started == best->started && t->id < best->id)) {
            best = t;
        }
    }
    return best;
}
static void host_run_one(host_task_t *ready)
{
    host_in_run_one++;
    host_go(ready);
    host_in_run_one--;
}

static int host_stop_worker_force_once(void)
{
    /* host-only fixture helper: let the ready higher-priority tasks (the
     * STOP worker, prio 7) run at once for one window each - the preemption
     * an idle scheduler window would give them - and leave the link task's
     * idle delay untouched.  When no worker is ready, run a freshly spawned
     * ordinary-request worker (fixture GREQ) for one window instead. */
    int picks[HOST_MAX_TASKS];
    int np = 0;
    host_task_t *rx = NULL;
    for (int i = 0; i < host_task_count; i++) {
        host_task_t *t = &host_tasks[i];
        if (t->prio >= 7 && t->state == 0) picks[np++] = i;
        else if (t->prio < 7 && t->state == 2) rx = t;
    }
    int mode = 1;
    if (host_debug_rt == 7) { fprintf(stderr, "RTCAPFORCE np=%d\n", np); for (int i = 0; i < host_task_count; i++) { host_task_t *t = &host_tasks[i]; fprintf(stderr, "RTCAPFORCE scan i=%d id=%d prio=%d state=%d started=%d obj=%p\n", i, t->id, t->prio, t->state, t->started, (void*)t->wait_obj); } fflush(stderr); }
    if (np == 0) {
        mode = 2;
        for (int i = 0; i < host_task_count; i++) {
            host_task_t *t = &host_tasks[i];
            if (t->prio < 7 && t->started == 0 && t->state == 0) { picks[np++] = i; break; }
        }
    }
    if (np == 0) return 0;
    if (rx != NULL) rx->state = 5;
    /* bound-with-timeout waiter (state 1): clear its semaphore registration
     * so the forced run cannot take a stale token; it stays parked.
     * (Not for the worker resumed by the running task's host_wake: that
     * path relies on the given token being handed to the waking task.) */
    for (int k = 0; k < np && host_in_run; k++) {
        host_task_t *pt = &host_tasks[picks[k]];
        if (pt->state == 1) {
            if (pt->wait_obj != NULL) {
                host_sem_t *sh = (host_sem_t *)pt->wait_obj;
                for (int wi = 0; wi < sh->nwaiters; wi++) {
                    if (sh->waiters[wi] == pt) {
                        for (int wj = wi; wj + 1 < sh->nwaiters; wj++) sh->waiters[wj] = sh->waiters[wj + 1];
                        sh->nwaiters--;
                        break;
                    }
                }
            }
            pt->wait_obj = NULL;
            pt->state = 0;
        }
    }
    tx_stream_flush();   /* any pending frame written before this call */
    for (int k = 0; k < np; k++) {
        if (host_tasks[picks[k]].state != 0) continue;
        if (host_capforce_skip_once && host_tasks[picks[k]].started && host_tasks[picks[k]].prio >= 7) {
            /* host fixture (CAPFORCE skip): leave this bound-with-timeout
             * priority waiter parked this once (its timeout is in the
             * future); the remaining runnable task runs instead. */
            host_capforce_skip_once = 0;
            continue;
        }
        if (host_debug_rt == 7) { fprintf(stderr, "RTCAPFORCE run id=%d state=%d started=%d\n", host_tasks[picks[k]].id, host_tasks[picks[k]].state, host_tasks[picks[k]].started); fflush(stderr); }
        host_run_one(&host_tasks[picks[k]]);
        /* the run either parked the task (state 1/2) or left it READY after
         * a nested preemption (the STOP worker ran inside this window and
         * this task is runnable again): let it run to its own park too, so
         * the frame it was writing completes inside this virtual instant.
         * A READY task left while ANOTHER run is still parked (host_in_run)
         * is not re-run here: its nested host_go already returned and a
         * further top-level run would race that park. */
        while (host_tasks[picks[k]].state == 0 && host_tasks[picks[k]].started) {
            if (host_in_run) break;
            int before_go = (int)host_go_serial;
            host_run_one(&host_tasks[picks[k]]);
            if ((int)host_go_serial == before_go) break;
        }
        tx_stream_flush();   /* the frame this (forced) run wrote is complete */
    }
    for (int i = 0; i < host_task_count; i++) {
        host_task_t *t = &host_tasks[i];
        if (t->state == 5) t->state = 2;
    }
    return mode;
}
static void host_spawn(TaskFunction_t fn, int prio)
{
    host_task_t *t = &host_tasks[host_task_count++];
    memset(t, 0, sizeof(*t));
    t->fn = fn;
    t->id = ++host_task_id_next;
    t->prio = prio;
    { const char *nm = NULL;
      for (int k = 0; k < host_created_n; k++) if (host_created_fns[k] == fn) { nm = host_created_names[k]; break; }
      t->name = nm; }
    t->started = 0;
    pthread_cond_init(&t->park_cv, NULL);
    pthread_mutex_init(&t->park_mu, NULL);
    pthread_cond_init(&t->cv, NULL);
    t->park_go = 0;
    t->joined = 0;
    if (pthread_create(&t->th, NULL, host_task_main, t) != 0) {
        fprintf(stderr, "host_spawn pthread_create failed\n");
        exit(2);
    }
}
static void host_join_one_task(host_task_t *t)
{
    if (t->joined) return;
    t->joined = 1;
    pthread_join(t->th, NULL);
}
static int host_preempt_armed = 0;
static int64_t host_preempt_t0 = 0;
#ifdef HOST_REAL_RESP_WAIT
/* Real-wait model: a scheduler window that ran a task stays open until the
 * run-until deadline or until nothing is ready and no armed wait remains. */
static int host_real_window_open = 0;
#endif
static int64_t host_ep_start = 0;
static int host_preempt_reported = 0;
static pthread_t host_preempt_th;
static int host_cur_is_preempt(void);
static void host_go(host_task_t *t);
static void host_wake_task(host_task_t *t);
static void host_resume_post(void);
static void host_sched_sem_drain(void);
static void host_run_until_impl(int64_t deadline_ms, int min_once);
static void host_run_until(int64_t deadline_ms) { host_run_until_impl(deadline_ms, 0); }
/* GATEWAKE: let the released task run at least one window (it parks again on
 * the response semaphore or the next idle delay). */
static void host_run_until_deadline(int64_t deadline_ms) { host_run_until_impl(deadline_ms, 1); }
/* 15R4B-3: capability observation counters as two short lines (printed by
 * CAPOBS and appended to CAPSNAP so every read sees the lock state and the
 * counters atomically with respect to the main-thread command stream). */
static void host_print_capobs(void)
{
#if FINDER_SIM_STOP_ENABLED
#if defined(HOST_RT_HOOKS)
    extern host_cap_obs_t host_cap_obs;
    printf("capobs cap_tx_attempts=%ld partial_tx=%d partial_done_hook=%d last_tx_writer=%d tx_start_in_stop=%d tx_stop_after_partial=%d alloc_plain=%ld alloc_plain_avoided=%ld alloc_chal=%ld alloc_chal_n=%d pending_skip=%u pending_skip_retired=%u alloc_zero=%d on_resp_noauth=%d on_resp_ord_slot=%d stop_filter_calls=%d stop_filter_took=%d caplock=%d\n",
           host_cap_obs.cap_tx_attempts, host_cap_obs.partial_tx, host_cap_obs.partial_done_hook,
           host_cap_obs.last_tx_writer, host_cap_obs.tx_start_in_stop, host_cap_obs.tx_stop_after_partial,
           host_cap_obs.alloc_plain, host_cap_obs.alloc_plain_avoided, host_cap_obs.alloc_chal,
           host_cap_obs.alloc_chal_n, (unsigned)host_cap_obs.pending_skip, (unsigned)host_cap_obs.pending_skip_retired,
           host_cap_obs.alloc_zero, host_cap_obs.on_resp_noauth,
           host_cap_obs.on_resp_ord_slot, host_cap_obs.stop_filter_calls, host_cap_obs.stop_filter_took,
           host_caplock_current());
    printf("capobsraw on_resp_calls=%d cap_on_resp_took=%d late_reply_rejected=%d late_commit_by_resp=%d\n",
           host_cap_obs.on_resp_calls, host_cap_obs.cap_on_resp_took,
           host_cap_obs.late_reply_rejected, host_cap_obs.late_commit_by_resp);
#else
    printf("capobs unsupported\n");
#endif
#else
    printf("capobs unsupported\n");
#endif
}
static void host_run_until_impl(int64_t deadline_ms, int min_once)
{
    host_in_pump = 1;
    int any_ran = 0;
#ifdef HOST_REAL_RESP_WAIT
    host_real_window_open = 0;
#endif
    for (;;) {
        host_cap_tx_fault_poll();
        if (host_stop_serve_yield && !host_stop_serve_active) {
            /* higher-priority STOP worker became ready during a press: let
             * it run at once (a preemption inside this virtual instant) */
            host_task_t *wk = NULL;
            for (int wi = 0; wi < host_task_count; wi++) {
                host_task_t *wt = &host_tasks[wi];
                if (wt->state == 0 && wt->prio >= 7) { wk = wt; break; }
            }
            if (wk != NULL) {
                if (host_debug_rt == 7) { fprintf(stderr, "RTPREEMPT worker id=%d t=%lld\n", wk->id, (long long)host_now_ms()); fflush(stderr); }
                host_stop_serve_active = 1;   /* keep this window open for its resume */
                host_stop_serve_yield = 0;    /* cleared by host_go when the worker runs */
                host_run_one(wk);
                host_stop_serve_active = 0;
            }
        }
#ifdef HOST_REAL_RESP_WAIT
        /* Watchdog: a task blocked for a long time in an armed finite wait
         * while the scheduler has nothing to run is released so the main
         * thread never hangs on a firmware wait that the peer never wakes.
         * (Only when the virtual clock has reached the run-until window and
         * the armed wait's own nominal deadline would be passed.) */
        {
            for (int i = 0; i < host_task_count; i++) {
                host_task_t *t = &host_tasks[i];
                if (t->state == 1 && t->real_wait_armed && t->wake_ms >= 0 &&
                    host_now_ms() >= deadline_ms && deadline_ms >= t->wake_ms) {
                    /* The peer never woke this finite wait and the run-until
                     * window already covers its nominal deadline: the wait
                     * expires (xSemaphoreTake returns pdFALSE, as in
                     * FreeRTOS).  Earlier windows never end the wait. */
                    t->real_wait_woken = 0;
                    host_wake(t);
                }
            }
        }
#endif
        host_task_t *ready = host_pick_ready();
        if (host_lock_parked() && ready == host_lock_t2 && host_lock_mode == 2) {
            /* The fixture holds s_stop_lock in the link task's name while
             * that task is parked: the task must not run again before
             * LOCK_RELEASE (mode 2 wakes it), so the window ends here.  The
             * window's virtual-time deadline then caps the clock advance
             * (RUNMS k / LOCK_RUN k never jump past the requested end).
             * Before the hook parks it (host_lock_mode 1: armed) the task
             * keeps polling so it reaches the hook. */
            break;
        }
        if (ready != NULL) {
            host_run_one(ready);
            any_ran = 1;
#ifdef HOST_REAL_RESP_WAIT
            host_real_window_open = 1;
#endif
            continue;
        }
#ifdef HOST_REAL_RESP_WAIT
        /* Any task in an armed real wait while nothing is ready: stop the
         * window early unless a window is already open (a task that blocked
         * during an open window stays inside the same run-until window, so
         * the clock can reach its deadline).  The main thread's virtual
         * clock then advances to the next wake/deadline. */
        {
            int armed = 0;
            for (int i = 0; i < host_task_count; i++) {
                if (host_tasks[i].state == 1 && host_tasks[i].real_wait_armed) armed++;
            }
            if (armed > 0 && !host_real_window_open) {
                break;
            }
        }
#endif

        /* Episode boundary (RUNB) -- placed AFTER the CDC-ready wake so data
         * queued while the link task idles is consumed inside the same
         * episode (same tick); otherwise the episode ends here. */
        if (host_preempt_armed && any_ran) {
            host_preempt_reported = 1;
            break;
        }
        /* nearest timed wakeup */
        bool any_timed = false;
        int64_t next_wake = INT64_MAX;
        for (int i = 0; i < host_task_count; i++) {
            host_task_t *t = &host_tasks[i];
            if ((t->state == 1 || t->state == 2) && t->wake_ms >= 0) {
                any_timed = true;
                if (t->wake_ms < next_wake) next_wake = t->wake_ms;
            }
        }
        int64_t target;
        if (!any_timed || next_wake > deadline_ms) {
            target = deadline_ms;
        } else {
            target = next_wake;
        }
#ifdef HOST_REAL_RESP_WAIT
        /* A task blocked in an armed finite wait owns the clock: the window
         * only advances to that task's nominal wake, never past it.  Once
         * the clock is at (or past) its nominal deadline the remaining
         * hand-back window may run to the caller's deadline so the task can
         * finish its own bookkeeping after the expired wait. */
        int armed_live = 0;
        for (int i = 0; i < host_task_count; i++) {
            host_task_t *t = &host_tasks[i];
            if (t->state == 1 && t->real_wait_armed && t->wake_ms >= 0) {
                if (t->wake_ms > host_now_ms()) {
                    armed_live = 1;
                    if (t->wake_ms < target) target = t->wake_ms;
                }
            }
        }
        (void)armed_live;
#endif
        if (target > host_now_ms()) {
            h_now_us_ = target * 1000;
        }
        if (host_now_ms() >= deadline_ms) {
            /* The window ends at deadline_ms: a task delayed to exactly the
             * deadline is not woken (no time passes beyond the window). */
            if (!min_once || any_ran) break;
            min_once = 0;   /* one scheduling window must run at least once */
        }
        for (int i = 0; i < host_task_count; i++) {
            host_task_t *t = &host_tasks[i];
            if (host_lock_mode == 2 && t == host_lock_t2 && t->state == 1 && t->wait_obj == (void *)host_lock_wake_v) {
                /* lock-holder fixture: the holder blocked in the lock wait
                 * pending release of the holder (LOCK_HOLD armed: not yet
             * holding; the link task keeps running until its own give)
                 * stays parked while the fixture holds the lock in its name;
                 * CDC data being available must not wake it, and there is no
                 * timed wake (LOCK_RELEASE resumes it) */
            } else if (t->state == 2 && t->wake_ms <= host_now_ms()) {
                if (t->wake_ms <= host_now_ms()) t->state = 0;
            } else if (t->state == 1 && t->wake_ms >= 0 && t->wake_ms <= host_now_ms() && host_stop_block_worker == t && host_stop_block_deadline > 0) {
                /* the fixture's long bounded wait: its deadline reached while
                 * the main loop (RUNMS) is advancing the clock -> the worker
                 * resumes with pdFALSE right here (same instant) */
                host_stop_block_worker = NULL; host_stop_block_deadline = 0;
                t->state = 0; t->real_wait_woken = 0; t->task_waits_rx = 0;
            } else if (t->state == 2 && t->task_waits_rx && rq_count() > 0 &&
                       !(host_gate_en && host_gate_repoll && host_gate_gate_waiting)) {
                /* CDC IN bytes are available: the idle poll of link_task
                 * wakes as soon as the endpoint is non-empty (the real
                 * TinyUSB read returns at once). */
                t->state = 0;
            } else if (t->state == 1 && t->wake_ms >= 0 && t->wake_ms <= host_now_ms()) {
                host_wake(t);
            }
        }
        if (host_now_ms() >= deadline_ms && host_pick_ready() == NULL) {
            break;
        }
        if (host_now_ms() >= deadline_ms && !any_timed) {
            break;
        }
    }
    host_cur_task = NULL;
    host_in_pump = 0;
    tx_stream_flush();
}

static void host_run_until_ready_only(void)
{
    /* Deprecated helper: zero-length bounded run (no task can run without
     * making progress; the scheduler now always dispatches ready tasks). */
    host_run_until(host_now_ms());
}

/* ---------------- blocking primitives for the patch copy ---------------- */
/* firmware/main/usb_link.c (compiled with -DHOST_RT_HOOKS and included
 * above) routes its RTOS primitives here so a blocking take really blocks
 * (task waits, priority scheduler runs other tasks) instead of returning
 * immediately as the product-source stub does. */
void host_task_enter(void) { /* called at task function entry; nothing to do */ }
void host_task_rx_wait(void) { /* RX wait is the firmware's poll loop (tinyusb_cdcacm_read + H_DELAY) */ }
BaseType_t host_take(SemaphoreHandle_t s, TickType_t wait)
{
    return xSemaphoreTake(s, wait);
}
BaseType_t host_give(SemaphoreHandle_t s)
{
    return xSemaphoreGive(s);
}
void host_delay(TickType_t ticks)
{
    vTaskDelay(ticks);
}

/* ---------------- capacity guard for GUARD_STOP ---------------- */
#define GUARD_PAD 16384
#define STOP_GUARD_SLOTS 4
static uint8_t host_guard_slots[STOP_GUARD_SLOTS][896 + GUARD_PAD];
static size_t host_guard_used = 0;
static int host_guard_armed = 0;
static void *guard_alloc(size_t sz)
{
    if (!host_guard_armed) return calloc(1, sz);
    if (sz > 65536) return calloc(1, sz);
    if (host_guard_used >= STOP_GUARD_SLOTS) return NULL;
    uint8_t *p = host_guard_slots[host_guard_used++];
    memset(p, 0xAA, sz + GUARD_PAD);
    return p;
}
static void guard_free(void *p)
{
    if (!host_guard_armed) { free(p); return; }
    for (size_t i = 0; i < host_guard_used; i++) {
        if (host_guard_slots[i] == (uint8_t *)p) {
            memset(p, 0xDD, 896 + GUARD_PAD);
            return;
        }
    }
    free(p);
}
static int guard_ok(void)
{
    for (size_t i = 0; i < host_guard_used; i++) {
        for (int k = 0; k < GUARD_PAD; k++) {
            if (host_guard_slots[i][896 + k] != 0xAA) return 0;
        }
    }
    return 1;
}
#ifdef HOST_GUARD
void *cjson_guard_alloc(size_t sz) { return guard_alloc(sz); }
void cjson_guard_free(void *p) { guard_free(p); }
#endif

/* ---------------- boot-time state probe (host only) ---------------- */
static void host_boot_probe(void)
{
    fprintf(stderr, "PROBE counter=%u recent=%u,%u,%u,%u pending_hello=%u pending=%u hello_ptr=%p id=%s\n",
            (unsigned)s_seq_counter, (unsigned)s_seq_recent[0], (unsigned)s_seq_recent[1],
            (unsigned)s_seq_recent[2], (unsigned)s_seq_recent[3],
            (unsigned)s_pending_hello_seq, (unsigned)s_pending_seq, (void *)&s_pending_hello_seq, s_device_id);
}
/* ---------------- main ---------------- */
/* Preemption boundary for RUNB: after a task (possibly several back-to-back
 * wakes of the same delayed task) the scheduler stops and returns control to
 * the test when only the caller-thread task is ready and no other task is
 * ready.  host_now_ms() does not advance inside a boundary episode. */
int main(void)
{
    static char line[262144];
    memset(host_nvs_secret, 0x33, sizeof(host_nvs_secret));
    host_nvs_secret_ok = true;
    const char *hx = getenv("PHASE15R4A_SECRET");
    if (hx != NULL && strlen(hx) == 64) {
        for (int i = 0; i < 32; i++) {
            unsigned v = 0;
            if (sscanf(hx + i * 2, "%2x", &v) == 1) host_nvs_secret[i] = (uint8_t)v;
        }
    }
    const char *did = getenv("PHASE15R4A_DEVICE_ID");
    if (did == NULL) did = "phase15r4a-sim-device-0001";
    /* The in-memory NVS stub is read during usb_link_start(); seed the
     * fictitious identity before the NVS name is evaluated. */
    snprintf(host_nvs_device_id, sizeof(host_nvs_device_id), "%s", did);
    int64_t boot_ms = host_now_ms();
    setvbuf(stderr, NULL, _IONBF, 0);
    host_debug_rt = getenv("PHASE15R4A_DEBUG") ? atoi(getenv("PHASE15R4A_DEBUG")) : 0;
    host_dbg_read = getenv("PHASE15R4A_DBG_READ") ? 1 : 0;
    host_dbg_sched = getenv("PHASE15R4A_DBG_SCHED") ? atoi(getenv("PHASE15R4A_DBG_SCHED")) : 0;
    host_dbg_wait = getenv("PHASE15R4A_DBG_WAIT") ? atoi(getenv("PHASE15R4A_DBG_WAIT")) : 0;
    host_trace_nowait = getenv("PHASE15R4A_TRACE_NOWAIT") ? 1 : 0;
    host_dbg_sched = getenv("PHASE15R4A_DBG_SCHED") ? atoi(getenv("PHASE15R4A_DBG_SCHED")) : 0;
    host_stop_block_debug = getenv("PHASE15R4A_SBW") ? atoi(getenv("PHASE15R4A_SBW")) : 0;
    s_host_blocking_enabled = true;
    usb_link_start();
    snprintf(s_device_id, sizeof(s_device_id), "%s", did);
    h_tick_off_ = boot_ms;
    h_now_us_ = 0;
    host_sched_sem_init();
    for (int i = 0; i < host_created_n; i++) host_spawn(host_created_fns[i], host_created_prio[i]);
    finder_obs_init(getenv("PHASE15R4A_BUILD") ? getenv("PHASE15R4A_BUILD") : "host", 0, boot_ms);
    (void)0;
    while (fgets(line, sizeof(line), stdin)) {
        line[strcspn(line, "\r\n")] = 0;
        if (strncmp(line, "RX ", 3) == 0) {
            /* 15R4B-3: register the product handles with the harness before
             * any data arrives (the lock-holder fixture needs the s_stop_lock
             * handle and the give hook); idempotent */
            {
                extern SemaphoreHandle_t host_tx_lock_handle(void); void host_tx_lock_register(SemaphoreHandle_t);
                extern SemaphoreHandle_t host_stop_sem_get_chain(void); void host_stop_sem_register(SemaphoreHandle_t);
                extern SemaphoreHandle_t host_stop_lock_get_chain(void); void host_stop_lock_register(SemaphoreHandle_t);
                host_tx_lock_register(host_tx_lock_handle());
                host_stop_sem_register(host_stop_sem_get_chain());
                host_stop_lock_register(host_stop_lock_get_chain());
            }
            rq_push_hex(line + 3);

            for (int hi = 0; hi < host_task_count; hi++) {
                host_task_t *gt = &host_tasks[hi];
                    if (gt->state == 1 && gt->wait_obj == NULL && gt->wake_ms > host_now_ms() + 1) {
                    gt->wake_ms = host_now_ms() + 1;   /* peer reply queued: release the gate */
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
                    if (gt->id == 1) { extern void host_chain_add_ev(int kind, int a, int b); host_chain_add_ev(0, 6, 0); }
                    else host_chain_add_ev(0, 7, gt->id);
#endif
                }
            }
            printf("OK rx %zu %lld reads=%ld\n", rq_count(), (long long)host_now_ms(), host_rx_reads);
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "RXQ ", 4) == 0) {
            rq_push_hex(line + 4);
            printf("OK rxq %zu %lld\n", rq_count(), (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "STOPREPLY_PUSH ", 15) == 0) {
            /* 15R4B-3 host-only reply queue: the test delivers the relay's
             * STOP RESP bytes just before the firmware's next RX poll (the
             * tick that dispatched TOUCH had no reply yet).  The bytes are
             * queued on the CDC OUT side; the firmware's link task performs
             * the next read itself and the product RX code routes/applies
             * the reply, so the reply arrives after the press. */
            const char *hx = line + 15;
            size_t n = strlen(hx);
            int before = (int)rq_count();
            if (n > 0 && n < 14000 && (n % 2) == 0) rq_push_hex(hx);
            printf("OK stopreply_push %zu %zu\n", rq_count() - (size_t)before,
                   rq_count());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CAPFORCE") == 0 || strncmp(line, "CAPFORCE ", 9) == 0) {
            /* host-only: wake the worker parked on s_stop_sem for one take */
            { const char *fa = line + 8; while (*fa == ' ') fa++;
              host_capforce_skip_once = (strncmp(fa, "skip", 4) == 0) ? 1 : 0; }
            int n = host_stop_worker_force_once();
            printf("OK capforce %d t=%lld txw=%ld txlog=%zu ring=%zu\n", n, (long long)host_now_ms(), host_tx_writes, host_txlog_len, (size_t)(host_txring_head - host_txring_tail));
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CAPALL") == 0 || strcmp(line, "CAPALLP") == 0) {
            /* host-only 15R4A-2: one scheduler window (20 ms) where every
             * runnable task runs once per dispatch in priority order - the
             * host model of the fixture's responder context calling the
             * firmware's bounded tx_service (CAPTSRV) after each run, so a
             * task that becomes ready during the window is dispatched like a
             * real FreeRTOS preemption (RX polls / TX queue between runs). */
#if FINDER_SIM_STOP_ENABLED
#if defined(HOST_RT_HOOKS)
            int ran = 0;
            {
                const char *drv = line + 6;
                while (*drv == ' ') drv++;
                host_capall_press_pending = (drv[0] == 'P' || drv[0] == 'p') ? 1 : 0;
            }
            for (int round = 0; round < 24; round++) {
                int picked = -1;
                for (int i = 0; i < host_task_count; i++) {
                    host_task_t *t = &host_tasks[i];
                    if (t->state == 0 && (picked < 0 || t->prio > host_tasks[picked].prio)) picked = i;
                }
                if (picked < 0) break;
                host_cap_tx_fault_poll();
                host_run_one(&host_tasks[picked]);
                tx_stream_flush();
                ran++;
                host_cap_tx_fault_poll();
                usb_link_sim_cap_tx_service(0);
                tx_stream_flush();
                /* host fixture: a host STOP press (same call as the PRESS
                 * command: usb_link_stop_press) is applied once per round
                 * when CAPALLP was requested for this window; the responder
                 * context then runs the STOP worker (prio 7) at the next
                 * dispatch. */
                if (host_capall_press_pending) {
                    host_capall_press_pending = 0;
                    (void)usb_link_stop_press();
                    tx_stream_flush();
                }
            }
            printf("OK capall ran=%d t=%lld\n", ran, (long long)host_now_ms());
#else
            printf("OK capall unsupported\n");
#endif
#else
            printf("OK capall unsupported\n");
#endif
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CAPTSRV") == 0) {
            /* host-only 15R4A-2: the harness main thread plays the separate
             * TX-owner context (the STOP worker is parked in a long bounded
             * wait; the RX/link task keeps polling).  Calls the firmware's
             * own bounded/non-blocking tx_service. */
#if FINDER_SIM_STOP_ENABLED
#if defined(HOST_RT_HOOKS)
            host_cap_tx_fault_poll();
            usb_link_sim_cap_tx_service(0);
#endif
            printf("OK captsrv t=%lld reads=%ld\n", (long long)host_now_ms(), host_rx_reads);
#else
            printf("OK captsrv unsupported\n");
#endif
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "SYNC") == 0) {
            /* host-only: yield the main thread briefly so the resident task
             * threads can hand back (queued CDC IN bytes / pending TX) while
             * no firmware task is being dispatched (no virtual time passes). */
            struct timespec hts = {0, 2000000};
            nanosleep(&hts, NULL);
            {
                int task_ready = 0;
                for (int i = 0; i < host_task_count; i++) if (host_tasks[i].state == 0) task_ready++;
                printf("OK sync t=%lld reads=%ld ready=%d\n", (long long)host_now_ms(), host_rx_reads, task_ready);
            }
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "CAPRUN", 6) == 0 && (line[6] == 0 || line[6] == ' ')) {
            /* host-only 15R4A-2: run the firmware tasks in bounded virtual
             * windows (like RUNMS).  After each window the harness plays the
             * role of a separate responder context (the relay work that, on
             * a real host/board, is another thread): it checks the challenge
             * TX slot and calls the firmware's own bounded tx_service(0),
             * never the link task and never inside the RX loop. */
#if FINDER_SIM_STOP_ENABLED
            long amount = line[6] == ' ' ? atol(line + 7) : 0;
            if (amount <= 0) amount = 500;
            if (host_debug_rt == 7 && host_stop_sem_v != NULL) {
                int w0 = host_stop_sem_v->count, nw = host_stop_sem_v->nwaiters;
                fprintf(stderr, "RTCAPRUN stop_sem=%p count=%d nwaiters=%d nw_task=%p dec=%d\n", (void*)host_stop_sem_v, w0, nw, nw ? (void*)host_stop_sem_v->waiters[0] : NULL, nw ? (int)(host_stop_sem_v->waiters[0] - host_tasks) : -1);
                fflush(stderr);
            }
            long step = amount < 50 ? amount : 50;
            host_run_until(host_now_ms() + step);
            usb_link_sim_cap_tx_service(0);
            for (long left = amount - step; left > 0; left -= step) {
                long piece = left < step ? left : step;
                host_run_until(host_now_ms() + piece);
                usb_link_sim_cap_tx_service(0);
            }
            printf("OK caprun %ld t=%lld reads=%ld timeouts=%ld writes=%ld flushes=%ld\n",
                   amount, (long long)host_now_ms(), host_rx_reads, host_rx_timeouts,
                   host_tx_writes, host_tx_flushes);
            fflush(stdout);
#else
            printf("OK caprun unsupported\n");
            fflush(stdout);
#endif
            continue;
        }
        if (strncmp(line, "STOP_BLOCK", 10) == 0 && (line[10] == 0 || line[10] == ' ')) {
            /* host-only 15R4A-2 fixture: park the STOP worker inside a long
             * bounded wait (as if a STOP request arrived and was captured),
             * then let the other tasks run for the window described by
             * STOP_RUN.  STOP_BLOCK [wait_ticks] / STOP_UNBLOCK. */
            extern int host_seen_give_ext(void);
            extern void host_clear_give_ext(void);
            unsigned long want = line[10] == ' ' ? strtoul(line + 11, NULL, 10) : 100000ul;
            {
                extern void *host_sem_handle_get(void);
                extern void host_sem_handle_set(void *h, int count);
                void *sh = host_sem_handle_get();
                int held = 1;   /* stopped main thread: always the scheduler */
#ifdef DBG_SB
                fprintf(stderr, "SB cur=%p running=%p\n", (void*)host_cur_task, (void*)host_running);
#endif
#ifdef DBG_SB
                fprintf(stderr, "SB cur=%p running=%p\n", (void*)host_cur_task, (void*)host_running);
#endif
                host_clear_give_ext();
                if (sh != NULL) {
                    extern int host_block_idx;
                    host_task_t *w0 = &host_tasks[host_block_idx];
                    int worker_waiting0 = (w0->state == 1 && w0->wait_obj != NULL &&
                                           w0->wait_obj != (void *)host_stop_sem_v);
                    /* normal idle worker: leave the STOP semaphore as it is
                     * (the give below wakes it); fixture long wait: clear */
                    if (worker_waiting0) host_sem_handle_set(sh, 0);
                }
                /* host-only model: the STOP_BLOCK fixture represents a STOP
                 * worker that is ALREADY parked inside its long bounded wait
                 * (as if a STOP request arrived and was captured by a worker
                 * between protocol frames).  The worker thread is left
                 * parked where it is; the scheduler thread plays its wait. */
                host_stop_block_flag = 1;
#ifdef DBG_SB
                fprintf(stderr, "SB flag set sh=%p want=%lu\n", sh, want);
#endif
#ifdef DBG_SB
                { host_sem_t *hh = (host_sem_t *)sh; fprintf(stderr, "SB sh count=%d nwait=%d ptr=%p stopv=%p\n", hh ? hh->count : -1, hh ? hh->nwaiters : -1, sh, (void*)host_stop_sem_v); }
                { extern void host_dump_task_waits(void); host_dump_task_waits(); }
#endif
                {
                    extern int host_block_idx;
                    host_task_t *bt = &host_tasks[host_block_idx];
                    int worker_waiting = (bt->state == 1 && bt->wait_obj != NULL &&
                                          bt->wait_obj != (void *)host_stop_sem_v);
                    if (worker_waiting) {
                        host_cur_task = bt;
                        host_stop_block_flag = 0;
                        /* the worker already sits in a long bounded wait
                         * (e.g. a STOP reply wait): mark it as the
                         * STOP_BLOCK'ed wait and pump the other tasks (link
                         * RX) until the wait's deadline */
                        host_stop_block_pump(bt, (TickType_t)want);
                        host_cur_task = NULL;
                        /* 15R4B-3 host-only: STOP_RUN <ms> can then advance
                         * the virtual clock in windows where the STOP worker
                         * stays parked (lock held) while other tasks run. */
                        host_stop_block_debug = 1;
                    } else {
                        /* the worker is in its normal idle loop (20 ms poll
                         * of the STOP semaphore): it IS given the STOP
                         * semaphore below, so it must keep running.  Run the
                         * scheduler windows; the STOP sem give is consumed by
                         * the worker as usual. */
                        host_stop_block_flag = 0;
                        host_cur_task = NULL;
                    }
                }
                printf("OK stopblock held=%d give=%d t=%lld reads=%ld tasks=%d\n", held, host_seen_give, (long long)host_now_ms(), host_rx_reads, host_task_count);
            }
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "STOP_RUN", 8) == 0 && line[8] == ' ') {
            /* host-only: run the scheduler window (like RUNMS) from the task
             * context again, so a STOP_BLOCK'ed worker keeps its state. */
            long amount = atol(line + 9);
            host_run_until(host_now_ms() + amount);
            printf("OK stoprun t=%lld reads=%ld pend_active=%d\n", (long long)host_now_ms(), host_rx_reads, (int)s_pending_active);
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "LOCK_HOLD", 9) == 0) {
            /* 15R4B-3 host-only: park the link task on the state lock
             * (s_stop_lock): it holds the lock and waits on the host-only
             * wake semaphore; LOCK_RUN advances virtual time in windows in
             * which the holder stays parked (other tasks never take the
             * lock); LOCK_RELEASE gives the wake semaphore and the holder
             * releases the lock.  A test-only lock-holder model. */
            uint32_t hold_ms = line[9] == ' ' ? (uint32_t)strtoul(line + 10, NULL, 10) : 0u;
            int armed = host_lock_hold(hold_ms);
            printf("OK lockhold armed=%d t=%lld\n", armed, (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "LOCK_RELEASE") == 0) {
            /* the wake token makes the parked s_stop_lock hole true: the
             * holder returns from its blocking take, gives the lock and
             * continues in the firmware; it is then scheduled by the next
             * RUNMS window like any other task */
            host_lock_release();
            printf("OK lockrelease t=%lld\n", (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "LOCK_RUN", 8) == 0 && line[8] == ' ') {
            long amount = atol(line + 9);
            if (amount < 0) amount = 0;
            host_lock_run(amount);
            printf("OK lockrun t=%lld reads=%ld\n", (long long)host_now_ms(), host_rx_reads);
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "STOP_UNBLOCK") == 0) {
            extern void *host_sem_handle_get(void);
            extern void host_sem_handle_set(void *h, int count);
            extern int host_seen_give_ext(void);
            host_sem_handle_set(host_sem_handle_get(), 1);
            printf("OK stopunblock give=%d t=%lld\n", host_seen_give_ext(), (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "RUNB", 4) == 0 && (line[4] == 0 || line[4] == ' ')) {
            /* RUNB [max_ms]: run firmware tasks from the scheduler until the
             * task on the caller thread yields (blocked/delayed) - i.e. all
             * firmware tasks are blocked or delayed.  max_ms bounds the
             * virtual time the episode may consume (default 5). */
            long maxms = line[4] == ' ' ? atol(line + 5) : 5;
            if (maxms < 1) maxms = 1;
            int64_t t0 = host_now_ms();
            host_preempt_armed = 1;
            host_preempt_reported = 0;
            host_preempt_t0 = t0;
            host_preempt_th = pthread_self();
            host_run_until(t0 + maxms);
            host_preempt_armed = 0;
            if (host_dbg_sched) { fprintf(stderr, "RUNB t0=%lld t=%lld rep=%d nready=%d\n", (long long)t0, (long long)host_now_ms(), host_preempt_reported, host_pick_ready() != NULL); fflush(stderr); }
            printf("OK run %s t=%lld reads=%ld timeouts=%ld writes=%ld flushes=%ld waits=%ld takes=%ld\n",
                   host_preempt_reported ? "BOUND" : "MAX", (long long)host_now_ms(),
                   host_rx_reads, host_rx_timeouts, host_tx_writes, host_tx_flushes,
                   host_wait_calls, host_take_calls);
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "RUNTO ", 6) == 0 || strcmp(line, "RUNTO") == 0) {
            long long T = line[5] == ' ' ? atoll(line + 6) : host_now_ms();
            host_preempt_armed = 0;
            host_run_until(T);
            printf("OK runto %lld t=%lld reads=%ld timeouts=%ld writes=%ld flushes=%ld waits=%ld takes=%ld\n",
                   T, (long long)host_now_ms(), host_rx_reads, host_rx_timeouts,
                   host_tx_writes, host_tx_flushes, host_wait_calls, host_take_calls);
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "RUNTICK", 7) == 0 || strncmp(line, "RUNMS", 5) == 0) {
            /* RUNTICK [ticks]: advance virtual time in 1 ms steps.
             * RUNMS <ms>: advance in steps taken from the nearest timed wake
             * (bounded by ms): the firmware sleeps exactly until a timer or
             * port events, so this is the faithful virtual-time run. */
            int is_ms = strncmp(line, "RUNMS", 5) == 0;
            long ms = line[(is_ms ? 6 : 7) + (line[is_ms ? 6 : 7] == ' ' ? 0 : 0)];
            (void)ms;
            long amount = 4;
            if (is_ms) { amount = atol(line + 6); if (amount < 1) amount = 1; if (amount > 600000) amount = 600000; }
            else { amount = line[7] == ' ' ? atol(line + 8) : 4; if (amount < 1) amount = 1; if (amount > 60000) amount = 60000; }
            host_preempt_armed = 0;
            if (is_ms) {
                long long end = host_now_ms() + amount;
                host_run_until(end);
                if (host_lock_parked() && host_now_ms() < end) {
                    h_now_us_ = end * 1000;   /* holder parked: idle window */
                }
            } else {
                for (long i = 0; i < amount; i++) host_run_until(host_now_ms() + 1);
            }
            printf("OK %s %ld t=%lld reads=%ld timeouts=%ld writes=%ld flushes=%ld\n",
                   is_ms ? "runms" : "runtick", amount, (long long)host_now_ms(), host_rx_reads,
                   host_rx_timeouts, host_tx_writes, host_tx_flushes);
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "BOOT") == 0) {
            /* Host-only capacity probe knobs (env, default 0 = real sizes). */
            extern size_t host_resp_cap_override;
            extern size_t host_cap_resp_cap_override;
            if (getenv("PHASE15R4A_RESP_CAP")) host_resp_cap_override = (size_t)strtoul(getenv("PHASE15R4A_RESP_CAP"), NULL, 10);
            if (getenv("PHASE15R4A_CAPBODY_CAP")) host_cap_resp_cap_override = (size_t)strtoul(getenv("PHASE15R4A_CAPBODY_CAP"), NULL, 10);
            { extern int host_capdbg; host_capdbg = getenv("PHASE15R4A_CAPDBG") ? atoi(getenv("PHASE15R4A_CAPDBG")) : 0; }
#if HOST_CAP_CMDS
#endif
            { extern int host_tx_delay_ms; host_tx_delay_ms = getenv("PHASE15R4A_TXDELAY_MS") ? atoi(getenv("PHASE15R4A_TXDELAY_MS")) : 0; }
            host_gate_enable(getenv("PHASE15R4A_GATE_RESP") && atoi(getenv("PHASE15R4A_GATE_RESP")) ? 1 : 0);
            host_gate_repoll = getenv("PHASE15R4A_GATE_MODE") ? (atoi(getenv("PHASE15R4A_GATE_MODE")) == 0 ? 1 : 0) : 1;
            host_gate_dbg = getenv("PHASE15R4A_GATE_DBG") ? atoi(getenv("PHASE15R4A_GATE_DBG")) : 0;
            host_preempt_armed = 0;
            host_run_until_ready_only();
            printf("OK boot %lld\n", (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "STATS") == 0) {
            extern long host_ordinary_resp_completed, host_ordinary_resp_with_pending;
            extern long host_stop_resp_applied, host_stop_route_hits;
#if FINDER_SIM_STOP_ENABLED
            long ord_c = host_ordinary_resp_completed, ord_p = host_ordinary_resp_with_pending;
            long stop_a = host_stop_resp_applied, stop_r = host_stop_route_hits;
#else
            (void)host_ordinary_resp_completed; (void)host_ordinary_resp_with_pending;
            (void)host_stop_route_hits;
#endif
            (void)0;
#if FINDER_SIM_STOP_ENABLED
#else
            long ord_c = -1, ord_p = -1, stop_a = -1, stop_r = -1;
#endif
            printf("stats gate_waiting=%d stop_enter_started=%ld stop_enter_with_wait=%ld stop_task_entered=%ld gate_entered=%d gate_done=%d gate_calls=%d reads=%ld beacons=%ld ord_resp_completed=%ld ord_resp_with_pending=%ld stop_resp_applied=%ld stop_route_hits=%ld\n",
                   host_gate_gate_waiting, host_stop_enter_started, host_stop_enter_with_wait,
                   host_stop_task_entered, host_gate_entered, host_gate_done,
                   host_gate_calls, host_rx_reads, host_delay_ms_beacons,
                   ord_c, ord_p, stop_a, stop_r);
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "GBIND", 5) == 0 && (line[5] == ' ' || line[5] == 0)) {
            /* GBIND null | cap0 | cap1 | cap1s | slot <n>: descriptor-contract
             * checks on the REAL usb_link_response_bind / usb_link_request
             * refusal paths (host harness only). */
#if HOST_CAP_CMDS
            if (strstr(line, " stalecap") != NULL) {
                int sl = 5; sscanf(line + 6, "stalecap %d", &sl);
                static char stale_buf[64]; memset(stale_buf, 'S', sizeof(stale_buf) - 1); stale_buf[sizeof(stale_buf) - 1] = 0;
                link_response_t d; memset(&d, 0x5A, sizeof(d));
                d.status = 77; d.body = stale_buf; d.body_cap = 16384;
                bool b = usb_link_response_bind(&d, sl);
                /* refused request on the failed slot: must return at once */
                esp_err_t e = usb_link_request("GET", "/api/command", NULL, NULL, false, &d, 5, NULL);
                printf("gbind stalecap bind=%d rebound_body=%d rebound_cap=%zu rebound_status=%d pend_status=%d out_err=%d stale_first=%02x\n",
                       (int)b, d.body != NULL ? 1 : 0, d.body_cap, d.status, (int)usb_link_pending_status(), (int)e,
                       (unsigned char)stale_buf[0]);
                /* valid request on the same slot number once allocated (this
                 * command runs on the main thread, no firmware task runs
                 * here; no reply is queued -> the 5 ms wait ends in the
                 * timeout reset, never a hang in the harness) */
                host_cap_restore_slot(sl);
                bool b2 = usb_link_response_bind(&d, sl);
                esp_err_t e2 = usb_link_request("GET", "/api/command", NULL, NULL, false, &d, 5, NULL);
                host_cap_fail_slot(sl);
                printf("gbind stalecap2 bind=%d cap=%zu err=%d pend_status=%d\n", (int)b2, d.body_cap, (int)e2, (int)usb_link_pending_status());
                fflush(stdout);
                continue;   /* both lines are this command's answer; no OK line */
            } else if (strstr(line, " null") != NULL) {
                bool b = usb_link_response_bind(NULL, 0);
                esp_err_t e = usb_link_request("GET", "/api/command", NULL, NULL, false, NULL, 10, NULL);
                printf("gbind p1 bind=%d err=%d\n", (int)b, (int)e);
            } else if (strstr(line, " cap0") != NULL) {
                char junk[8] = "JUNK0";
                link_response_t d; memset(&d, 0x5A, sizeof(d));
                d.body = junk; d.body_cap = 0; d.status = 77;
                bool b = usb_link_response_bind(&d, 3);
                esp_err_t e = usb_link_request("GET", "/api/command", NULL, NULL, false, &d, 10, NULL);
                printf("gbind p2 err=%d bind=%d f0=%c f1=%c st=%d\n", (int)e, (int)b, junk[0], junk[1], d.status);
            } else if (strstr(line, " cap1s") != NULL) {
                char junk[8] = "JUNK1";
                link_response_t d; memset(&d, 0x5A, sizeof(d));
                d.body = junk; d.body_cap = 1; d.status = 77;
                esp_err_t e = usb_link_request("GET", "/api/command", NULL, NULL, false, &d, 10, NULL);
                printf("gbind p4 err=%d st=%d f0=%d f1=%c\n", (int)e, d.status, (int)(unsigned char)junk[0], junk[1]);
            } else if (strstr(line, " cap1") != NULL) {
                link_response_t d; link_response_t before; memset(&d, 0x5A, sizeof(d)); memcpy(&before, &d, sizeof(d));
                bool b = usb_link_response_bind(&d, 3);
                size_t c = usb_link_response_capacity(3);
                esp_err_t e = usb_link_request("GET", "/api/command", NULL, NULL, false, &d, 10, NULL);
                int untouched_before = (d.body == before.body && d.body_cap == before.body_cap);
                printf("gbind p3 err=%d bind=%d cap=%zu slot=%d code=%d body_cap=%zu\n", (int)e, (int)b, c, 3, untouched_before == 1 ? 0 : 1, d.body_cap);
            } else if (strstr(line, " zero") != NULL) {
                link_response_t d; memset(&d, 0, sizeof(d)); d.status = 77;
                esp_err_t e = usb_link_request("GET", "/api/command", NULL, NULL, false, &d, 10, NULL);
                printf("gbind zero err=%d st=%d\n", (int)e, d.status);
            } else if (strncmp(line + 6, "slot ", 5) == 0) {
                int slot = 0;
                if (sscanf(line + 11, "%d", &slot) == 1) {
                    link_response_t d; memset(&d, 0x5A, sizeof(d));
                    link_response_t before; memcpy(&before, &d, sizeof(d));
                    bool b = usb_link_response_bind(&d, slot);
                    size_t c = usb_link_response_capacity(slot);
                    int untouched = (d.body == before.body && d.body_cap == before.body_cap && d.status == before.status);
                    printf("gbind slot=%d bind=%d cap=%zu untouched=%d\n", slot, (int)b, c, untouched);
                }
            }
#else
            printf("gbind unsupported\n");
#endif
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "GBUFCAP", 7) == 0) {
            /* GBUFCAP <len> [ch]: call the static bounded copy helper directly
             * with a real guarded destination (cap = len+1 inside a canary
             * buffer).  Tests the copy layer's capacity-1 boundary. */
            size_t len = 0; unsigned ch = 'A';
            if (sscanf(line + 8, "%zu %x", &len, &ch) >= 1) {
                if (len > 60000) len = 60000;
                size_t cap = len + 1;
                size_t raw_sz = 32 + cap + 64;
                unsigned char *raw = (unsigned char *)malloc(raw_sz);
                unsigned char pat = 0x7E;
                memset(raw, pat, raw_sz);
                char *dst = (char *)(raw + 32);
                dst[0] = '\0';
                unsigned char *src = (unsigned char *)malloc(len + 1);
                for (size_t i = 0; i < len; i++) src[i] = (unsigned char)(ch & 0x7f);
                src[len] = '\0';
                /* sentinel right after the source: the copy must not read past len */
                bool ok = resp_body_copy(dst, cap, (const char *)src, len);
                int fo = 1, bo = 1;
                for (int i = 0; i < 32; i++) if (raw[i] != pat) fo = 0;
                for (int i = 0; i < 64; i++) if (raw[32 + cap + i] != pat) bo = 0;
                bool nul_ok = (dst[len] == '\0');
                int content_ok = 1;
                for (size_t i = 0; i < len; i++) if (dst[i] != (char)(ch & 0x7f)) content_ok = 0;
                bool ok2 = resp_body_copy(dst, 1, "", 0);   /* cap 1, empty */
                bool ok3 = resp_body_copy(dst, 0, (const char *)src, len);  /* cap 0 */
                int fo2 = 1;
                for (int i = 0; i < 32; i++) if (raw[i] != pat) fo2 = 0;
                printf("gbufcap len=%zu cap=%zu ok=%d fo=%d bo=%d nul=%d content=%d ok_empty_cap1=%d ok_cap0=%d fo_after=%d\n",
                       len, cap, (int)ok, fo, bo, (int)nul_ok, content_ok, (int)ok2, (int)ok3, fo2);
                free(raw);
                free(src);
            }
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "GOVL", 4) == 0 && line[4] == ' ') {
            /* GOVL <cap> <seq> <hex decoded payload>: run a sky.annotation
             * style reply through the real RESP reply path into a guarded
             * descriptor, then apply the firmware overlay parse rules. */
#if HOST_CAP_CMDS
            unsigned long cap = 0; unsigned seq = 7;
            char *hx = strchr(line + 5, ' ');
            if (hx != NULL) hx = strchr(hx + 1, ' ');
            if (hx != NULL && sscanf(line + 5, "%lu %u", &cap, &seq) == 2 &&
                strlen(hx) / 2 <= 20000) {
                hx++;
                size_t hl = strlen(hx), n = hl / 2;
                uint8_t *pl = (uint8_t *)malloc(n ? n : 1);
                for (size_t i = 0; i < n; i++) { unsigned v = 0; sscanf(hx + i * 2, "%2x", &v); pl[i] = (uint8_t)v; }
                int err = 0, st = 0, fo = 0, bo = 0, used = -1; size_t olen = 0;
                bool ok = host_cap_manual_resp(pl, n, (size_t)cap, (uint16_t)seq, &err, &st, &olen, &fo, &bo, &used);
                int on = 0, ot = 0, og = 0, orr = 0;
                if (ok && used >= 0) {
                    extern const char *host_cap_manual_body(int idx, size_t *len_out);
                    extern void host_overlay_parse(const char *body, int *out_n, int *out_total, int *out_valid_targets, int *out_reshaped);
                    size_t bl = 0; const char *bh = host_cap_manual_body(used, &bl);
                    char *tmp = (char *)malloc(bl + 1); memcpy(tmp, bh, bl); tmp[bl] = 0;
                    host_overlay_parse(tmp, &on, &ot, &og, &orr);
                    free(tmp);
                }
                printf("govl ok=%d err=%d status=%d len=%zu front=%d back=%d n=%d total=%d good=%d reshaped=%d\n", (int)ok, err, st, olen, fo, bo, on, ot, og, orr);
                host_cap_manual_free(used);
                free(pl);
            } else printf("govl ok=0 err=-202 status=0 len=0 front=0 back=0 n=0 total=0 good=0 reshaped=0\n");
#else
            printf("govl ok=0 err=-201 status=0 len=0 front=0 back=0 n=0 total=0 good=0 reshaped=0\n");
#endif
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "GBUF", 4) == 0 && line[4] == ' ') {
            /* GBUF <cap> <src_len> <ch-hex>: pure copy-layer probe. */
#if HOST_CAP_CMDS
            size_t cap = 0, sl = 0; unsigned ch = 0x41;
            if (sscanf(line + 5, "%zu %zu %x", &cap, &sl, &ch) >= 2) {
                extern void host_cap_gbuf(size_t cap, size_t src_len, unsigned ch, int *out_ok, int *out_front, int *out_back, int *out_nul, int *out_content, size_t *out_written);
                int ok = 0, fo = 0, bo = 0, nul = 0, content = 0; size_t wr = 0;
                host_cap_gbuf(cap, sl, ch, &ok, &fo, &bo, &nul, &content, &wr);
                printf("gbuf cap=%zu len=%zu ok=%d front=%d back=%d nul=%d content=%d written=%zu\n", cap, sl, ok, fo, bo, nul, content, wr);
            } else {
                printf("gbuf cap=0 len=0 ok=0 front=0 back=0 nul=0 content=0 written=0\n");
            }
#else
            printf("gbuf cap=0 len=0 ok=0 front=0 back=0 nul=0 content=0 written=0\n");
#endif
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "GMANUAL", 7) == 0) {
            /* GMANUAL <cap> <seq> <hex-payload>: guarded copy-layer trial
             * through the real handle_payload with a descriptor of exactly
             * `cap` usable bytes in slot 0. */
#if HOST_CAP_CMDS
            unsigned long cap = 0; unsigned seq = 0;
            char *hx = strchr(line + 8, ' ');
            if (hx != NULL) hx = strchr(hx + 1, ' ');
            if (hx != NULL && sscanf(line + 8, "%lu %u", &cap, &seq) == 2 &&
                strlen(hx) / 2 <= 20000) {
                hx++;
                size_t hl = strlen(hx), n = hl / 2;
                uint8_t *pl = (uint8_t *)malloc(n ? n : 1);
                for (size_t i = 0; i < n; i++) { unsigned v = 0; sscanf(hx + i * 2, "%2x", &v); pl[i] = (uint8_t)v; }
                int err = 0, st = 0, fo = 0, bo = 0, used = -1; size_t olen = 0;
                bool ok = host_cap_manual_resp(pl, n, (size_t)cap, (uint16_t)seq, &err, &st, &olen, &fo, &bo, &used);
                printf("gmanual ok=%d err=%d status=%d len=%zu front=%d back=%d used=%d pend_status=%d body_hex=", (int)ok, err, st, olen, fo, bo, used, (int)usb_link_pending_status());
                if (ok && used >= 0) {
                    extern const char *host_cap_manual_body(int idx, size_t *len_out);
                    size_t bl = 0; const char *bh = host_cap_manual_body(used, &bl);
                    for (size_t bi = 0; bi < bl; bi++) printf("%02x", (unsigned char)bh[bi]);
                }
                printf("\n");
                host_cap_manual_free(used);
                free(pl);
            } else {
                printf("gmanual ok=0 err=-202 status=0 len=0 front=0 back=0 used=-1 body_hex=\n");
            }
#else
            printf("gmanual ok=0 err=-201 status=0 len=0 front=0 back=0 used=-1 body_hex=\n");
#endif
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "GPOOLSLOT", 9) == 0) {
            /* GPOOLSLOT fail|restore <slot>: simulate a failed pool allocation
             * for one slot at boot (withdraw its buffer). */
#if HOST_CAP_CMDS
            int slot = -1;
            if (sscanf(line + 10, "%*s %d", &slot) == 1) {
                if (strncmp(line + 10, "fail", 4) == 0) host_cap_fail_slot(slot);
                else host_cap_restore_slot(slot);
            }
            printf("gpoolslot done %d\n", slot);
#else
            printf("gpoolslot done -1\n");
#endif
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "GPOOL", 5) == 0) {
            /* GPOOL: pool geometry + bind checks over every slot. */
            int okc = 0, bind_ok = 0, bind_null = usb_link_response_bind(NULL, 0) ? 1 : 0;
            int oob_lo = 0, oob_hi = 0;
            size_t cap_sum = 0;
            for (int i = 0; i < LINK_RESPONSE_SLOTS; i++) {
                size_t c = usb_link_response_capacity(i);
                cap_sum += c;
                link_response_t d; memset(&d, 0x5A, sizeof(d));
                bool b = usb_link_response_bind(&d, i);
                if ((c == 0) == !b) okc++;
                if (b && d.body == usb_link_response_buffer(i) && d.body_cap == c && d.status == 0 && d.body[0] == '\0') bind_ok++;
            }
            link_response_t d2;
            oob_lo = usb_link_response_bind(&d2, -1) ? 1 : 0;
            oob_hi = usb_link_response_bind(&d2, LINK_RESPONSE_SLOTS) ? 1 : 0;
            printf("gpool slots=%d max=%d failed=%d cap_sum=%zu cap_consistent=%d bind_ok=%d bind_null=%d oob_lo=%d oob_hi=%d oob_cap=%zu cap_neg=%zu cap_over=%zu\n",
                   LINK_RESPONSE_SLOTS, LINK_RESP_BODY_MAX, usb_link_response_pool_failed(), cap_sum,
                   okc, bind_ok, bind_null, oob_lo, oob_hi,
                   usb_link_response_capacity(LINK_RESPONSE_SLOTS), usb_link_response_capacity(-1),
                   usb_link_response_capacity(99));
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "GREQ", 4) == 0 && (line[4] == 0 || line[4] == ' ')) {
            /* GREQ [cap <n>] [slot <s>] [prefill <name>] [path <p>] [unbound]
             * Starts one REAL usb_link_request on the link task (which parks
             * in the reply wait at the end of the episode). */
#if HOST_CAP_CMDS
            int cap = -1, slot = LINK_RESPONSE_SLOTS - 1, unbound = 0;
            char path[256];
            strcpy(path, "/api/command");
            const char *prefill = NULL;
            static char prefill_buf[300];
            prefill_buf[0] = 0;
            if (line[4] == ' ') {
                char *rest = line + 5;
                while (*rest) {
                    if (strncmp(rest, "cap ", 4) == 0) { cap = atoi(rest + 4); rest += 4; }
                    else if (strncmp(rest, "slot ", 5) == 0) { slot = atoi(rest + 5); rest += 5; }
                    else if (strncmp(rest, "prefill ", 8) == 0) {
                        rest += 8;
                        if (strncmp(rest, "long", 4) == 0) { memset(prefill_buf, 'Z', 200); prefill_buf[200] = 0; }
                        else if (strncmp(rest, "stale", 5) == 0) { strcpy(prefill_buf, "STALE-OLD-BODY-0123456789"); }
                        rest += strcspn(rest, " ");
                    }
                    else if (strncmp(rest, "path ", 5) == 0) {
                        rest += 5; size_t pl = strcspn(rest, " ");
                        if (pl >= sizeof(host_req_path)) pl = sizeof(host_req_path) - 1;
                        memcpy(host_req_path, rest, pl); host_req_path[pl] = 0;
                        rest += strcspn(rest, " ");
                        strncpy(path, host_req_path, sizeof(path) - 1);
                        path[sizeof(path) - 1] = 0;
                        continue;
                    }
                    else if (strncmp(rest, "unbound", 7) == 0) { unbound = 1; rest += 7; }
                    else { rest++; continue; }
                    while (*rest == ' ') rest++;
                }
            }
            if (prefill_buf[0]) prefill = prefill_buf;
            host_req_cleanup();
            host_req_cap = cap;
            host_req_slot = slot;
            host_req_unbound = unbound;
            host_req_prefill = (char *)prefill;
            strncpy(host_req_path, path, sizeof(host_req_path) - 1);
            host_req_path[sizeof(host_req_path) - 1] = 0;
            host_spawn(host_req_worker, 6);
            printf("OK greq\n");
#else
            printf("OK greq unsupported\n");
#endif
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "GSTATUS", 7) == 0) {
#if HOST_CAP_CMDS
            bool ok = false;
            const char *r = host_req_get(&ok);
            fputs(r, stdout);
            printf("OK gstatus pend_status=%d\n", (int)usb_link_pending_status());
            if (ok) host_req_cleanup();
#else
            printf("req err=-1 status=0 cap=0 len=0 front=0 back=0 phase=0 bound=0 raw=0 body_hex=\n");
#endif
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "TIME") == 0) {
            printf("time=%lld reads=%ld timeouts=%ld chunk_max=%zu txw=%ld txf=%ld takes=%ld waits=%ld last_wait_task=%d last_wait_ticks=%u wait_start=%lld wait_wake=%lld\n",
                   (long long)host_now_ms(), host_rx_reads, host_rx_timeouts, host_rx_chunk_max,
                   host_tx_writes, host_tx_flushes, host_take_calls, host_wait_calls,
                   host_wait_last_task, (unsigned)host_wait_last_ticks,
                   (long long)host_wait_start_ms, (long long)host_wait_wake_ms);
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "PRESS") == 0) {
            int r = (int)usb_link_stop_press();
            if (r == 1) host_stop_serve_yield = 1;
            printf("press=%d t=%lld\n", r, (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "STOPAVAIL") == 0) {
            printf("OK stopavail %d %d\n", (int)usb_link_stop_available(), (int)usb_link_stop_active());
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "UIOBS", 5) == 0) {
            uint32_t gen = 0;
            if (line[5] == ' ') gen = (uint32_t)strtoul(line + 6, NULL, 10);
            usb_link_stop_ui_observed(gen);
            printf("OK uio\n"); fflush(stdout);
            continue;
        }
        if (strcmp(line, "CAP") == 0) {
            usb_link_sim_capability_t cap;
            usb_link_sim_capability(&cap);
#if FINDER_SIM_STOP_ENABLED
            { extern int host_cap_bound_verdict; printf("cap stop=%d sync=%d gen=%lu bound_verdict=%d\n", (int)cap.stop, (int)cap.sync,
                   (unsigned long)usb_link_link_generation(), host_cap_bound_verdict); }
#else
            printf("cap stop=%d sync=%d gen=%lu\n", (int)cap.stop, (int)cap.sync,
                   (unsigned long)usb_link_link_generation());
#endif
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "CAPGUARD", 8) == 0 && line[8] == ' ') {
            /* CAPGUARD <pool_slot> <cap>: host-only capacity probe */
            int slot = 0; unsigned long cap = 0;
            if (sscanf(line + 9, "%d %lu", &slot, &cap) == 2) {
#if FINDER_SIM_STOP_ENABLED
                extern int host_cap_resp_guard_dirty;
                extern int host_pool_object_dirty(int slot, size_t cap);
                printf("capguard dirty=%d cap_body_canary=%d pool_canary=%d\n",
                       usb_link_host_cap_guard_dirty(), host_cap_resp_guard_dirty,
                       host_pool_object_dirty(slot, (size_t)cap));
#else
                printf("capguard dirty=%d cap_body_canary=-1 pool_canary=-1\n",
                       usb_link_host_cap_guard_dirty());
#endif
                fflush(stdout);
                continue;
            }
        }
        if (strcmp(line, "CAPGUARD") == 0) {
            printf("capguard dirty=%d\n", usb_link_host_cap_guard_dirty());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CAPSNAP") == 0) {
            usb_link_host_cap_t cs;
            host_cap_lock_free_snapshot(&cs);
            printf("capsnap capstate=%d capdeadline=%lld capgen=%u cap_retired=%u,%u,%u,%u stop=%d sync=%d epoch=%u declared_epoch=%u linkgen=%u diag_seq=%u streak=%d next_attempt=%lld pend=%u pend_active=%d pending_hello=%u seqc=%u state=%d secret=%d sess=%d bound=%d frame=%d stopctx_state=%d stopctx_active=%d stopctx_seq=%u stopctx_deadline=%lld stopctx_gen=%u reason=%s stop_avail=%d sync_avail=%d press_last=%d link_down=%u\n",
                   cs.cap_state, (long long)cs.cap_deadline_ms, (unsigned)cs.cap_try_gen,
                   (unsigned)cs.cap_retired[0], (unsigned)cs.cap_retired[1], (unsigned)cs.cap_retired[2], (unsigned)cs.cap_retired[3],
                   cs.stop, cs.sync, (unsigned)cs.epoch, (unsigned)cs.declared_epoch, (unsigned)cs.link_generation,
                   (unsigned)cs.diag_seq, cs.fail_streak, (long long)cs.next_attempt_ms, (unsigned)cs.pending_seq,
                   cs.pending_active, (unsigned)cs.pending_hello_seq, (unsigned)cs.seq_counter, cs.state,
                   cs.has_secret, cs.session_set, cs.bound_key_set, cs.frame_key_set, cs.stop_ctx_state,
                   cs.stop_ctx_active, (unsigned)cs.stop_ctx_seq, (long long)cs.stop_ctx_deadline_ms,
                   (unsigned)cs.stop_ctx_generation, cs.stop_ctx_reason,
                   cs.stop_avail, cs.sync_avail, cs.press_last, (unsigned)cs.link_down);
            printf("lock hold=%d armed_ms=%lld parked_ev=%d hits=%d mode=%d\n", host_lock_mode == 2 ? 1 : 0,
                   host_lock_arm_ms, host_lock_parked_ev, host_lock_park_hits, host_lock_mode);
            host_print_capobs();
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "STOPPARAMS") == 0) {
            printf("stopparams n=%d stop_id=%s device_id=%s link_generation=%u seq=%u key=%s\n",
                   host_stop_params_n, host_stop_id_last, host_stop_dev_last,
                   (unsigned)host_stop_gen_last, host_stop_seq_last, host_stop_key_last);
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CAPSNAP2") == 0) {
            /* host-only: deferred-priority-writer observation + task states
             * (id:prio:state -> 0 ready, 1 blocked on sem, 2 delayed, 3 done) */
            int txfree = -1;
            printf("OK capsnap2 pri_lock_busy=%d txlock_free=%d tn=%d", host_cap_pri_lock_busy, txfree, host_task_count);
            /* 15R4B-3: task states captured here and emitted as plain bytes
             * (printf varargs of the task table printed wrong states) */
            host_snap2_capture();
            fputs(host_snap2_out, stdout);
            printf("\n");
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CAPWAKE") == 0) {
            /* host-only: arm the priority-worker preemption at the next pick */
            host_cap_wake_worker_armed = 1;
            printf("OK capwake\n");
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CAPAUTHFAIL") == 0) {
            /* host-only fault injection: the next link-task idle tick models
             * an authentication failure (secret unusable + capability clear) */
            host_cap_auth_fail_armed = 1;
            printf("OK capauthfail\n");
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CAPOBS") == 0) {
            host_print_capobs();
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CAPPART") == 0) {
#if FINDER_SIM_STOP_ENABLED
#if defined(HOST_RT_HOOKS)
            extern host_cap_obs_t host_cap_obs;
            host_cap_obs.partial_tx = 1;
            host_cap_obs.partial_done_hook = 0;
            host_cap_obs.partial_done = host_cap_partial_done;
            host_cap_obs.tx_start_in_stop = 0;
            host_cap_obs.tx_stop_after_partial = 0;
            printf("OK cappart t=%lld\n", (long long)host_now_ms());
#else
            printf("OK cappart unsupported\n");
#endif
#else
            printf("OK cappart unsupported\n");
#endif
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CAPLOCKTAKE") == 0) {
            int r = host_caplock_take();
            /* the caller reads caplock= from CAPOBS (the r= line predates the
             * caplock field); keep a value for older callers too */
            printf("caplocktake r=%d caplock=%d t=%lld\n", r, host_caplock_current(), (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CAPLOCKGIVE") == 0) {
#if FINDER_SIM_STOP_ENABLED
            extern SemaphoreHandle_t host_tx_lock_handle(void);
            SemaphoreHandle_t h = host_tx_lock_handle();
            if (host_caplock_taken && h != NULL) { xSemaphoreGive(h); }
#endif
            host_caplock_taken = 0;
            printf("OK caplockgive t=%lld\n", (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "GATEINFO") == 0) {
            printf("gateinfo en=%d armed=%d mode=%d entered=%d done=%d calls=%d cur=%p last_r=%d last_t=%lld park_ticks=%lu res_state=%d\n", host_gate_en, host_gate_armed_v, host_gate_mode, host_gate_entered, host_gate_done, host_gate_calls, (void*)host_gate_cur, host_gate_last_r, (long long)host_gate_last_t, host_gate_park_ticks, host_gate_cur ? ((host_task_t*)host_gate_cur)->state : -1);
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "GATEWAKE") == 0 || strcmp(line, "GATETIMEOUT") == 0) {
            /* Release the gate-held link task: GATEWAKE = peer reply queued
             * in the CDC IN queue; GATETIMEOUT = the 3000 ms reply wait
             * elapsed with no reply.  Both are the same firmware path: the
             * reply wait returns as timed out (the single link task cannot
             * poll RX while it waits), the task then runs its RX poll and
             * the queued reply (GATEWAKE only) is consumed and parsed. */
            int is_to = line[4] == 'T';
            host_task_t *g = (host_task_t *)host_gate_cur;
            if (g == NULL || g->state != 5) { printf("OK gatewake none\n"); fflush(stdout); continue; }
            host_gate_cur = NULL;
            host_gate_mode = is_to ? 2 : 1;
            host_restore_outside = is_to;
            /* The held task is parked inside host_switch_to_scheduler and
             * already posted its handback.  Mark it ready and resume it with
             * a directed host_go window. */
            g->state = 0;
            g->wake_ms = -1;
            g->park_go = 0;
            host_run_one(g);
            /* Post-timeout activity window: run the scheduler for up to 64
             * ticks so the resumed link task's RX poll consumes the queued
             * reply through the real handler.  Stops when the task blocks
             * again or the window budget is spent. */
            host_in_pump = 1;
            for (int s_i = 0; s_i < 64; s_i++) {
                int64_t tgt = host_now_ms() + 1;
                for (int i = 0; i < host_task_count; i++) {
                    host_task_t *tt = &host_tasks[i];
                    if (tt->state == 2 && tt->wake_ms >= 0 && tt->wake_ms < tgt) tgt = tt->wake_ms;
                }
                if (tgt > host_now_ms()) h_now_us_ = tgt * 1000;
                for (int i = 0; i < host_task_count; i++) {
                    host_task_t *tt = &host_tasks[i];
                    if (tt->state == 2 && tt->wake_ms <= host_now_ms()) tt->state = 0;
                }
                host_task_t *rdy = host_pick_ready();
                if (rdy != NULL) { host_run_one(rdy); continue; }
                if (host_gate_mode == 2 && s_i >= 2) break;
                if (g->state == 1 && g->wake_ms < 0) break;
                if (g->state == 3) break;
            }
            host_in_pump = 0;
            host_restore_outside = 0;
            host_gate_mode = 0;
            tx_stream_flush();
            printf("OK gatewake %d t=%lld rq=%zu reads=%ld state=%d entered=%d done=%d mode=%d last_r=%d last_t=%lld\n", is_to ? 0 : 1, (long long)host_now_ms(), rq_count(), host_rx_reads, g->state, host_gate_entered, host_gate_done, host_gate_mode, host_gate_last_r, (long long)host_gate_last_t);
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "GATEARM") == 0) {
            host_gate_repoll = 1;
            host_gate_armed_v = line[7] == ' ' ? atoi(line + 8) : 1;
            printf("OK gatearm %d entered=%d done=%d\n", host_gate_armed_v, host_gate_entered, host_gate_done);
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "GATEMODE") == 0) {
            /* GATEMODE 0 | 1: 0 = the waiting thread just takes the firmware
             * semaphore (default); 1 = timeout-on-repoll model (single link
             * task: nothing polls RX while it waits, its wait always
             * elapses).  TEST-ONLY scheduling model knob. */
            host_gate_repoll = line[8] == ' ' ? atoi(line + 9) : 1;
            printf("OK gatemode %d\n", host_gate_repoll);
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CTX") == 0) {
            usb_link_host_cap_t cs;
            host_cap_lock_free_snapshot(&cs);
            printf("ctx state=%d active=%d seq=%u link_gen=%u deadline_ms=%lld gen=%u reason=%s\n",
                   cs.stop_ctx_state, cs.stop_ctx_active, (unsigned)cs.stop_ctx_seq,
                   (unsigned)cs.link_generation, (long long)cs.stop_ctx_deadline_ms,
                   (unsigned)cs.stop_ctx_generation, cs.stop_ctx_reason);
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "OBS") == 0) {
            static char obs_json[8192];
            size_t olen = finder_obs_summary_json(obs_json, sizeof(obs_json), host_now_ms());
            printf("obs json=%s\n", olen > 0 ? obs_json : "{}");
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "OBSINIT ", 8) == 0) {
            char build[24] = "harness";
            unsigned reason = 0;
            long long now_ms = 0;
            sscanf(line + 8, "%23s %u %lld", build, &reason, &now_ms);
            /* The harness has already done its own boot-time
             * finder_obs_init() before this command loop; OBSINIT re-inits
             * the module the same way the archived harness did (a second
             * finder_obs_init, nothing else).  The real finder_obs.c keeps a
             * cumulative reader-side overwrite total (15R4A-5 export
             * accounting), so a reset() here would double count the boot
             * that never opened a session; the summary's "dropped" is the
             * current boot's ring overwrites (s_obs.dropped_events). */
            finder_obs_init(build, (uint32_t)reason, (int64_t)now_ms);
            printf("obsinit ok\n");
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "ECHO") == 0 || strncmp(line, "ECHO ", 5) == 0) {
            /* ECHO [prev]: the verbatim bytes the firmware's payload handler
             * received (decoded frame from s_rx_decoded), captured BEFORE
             * handle_payload ran.  The test passes exactly this buffer to the
             * relay as the reply of this board. */
            int have = host_echo_rr;
            int idx = have > 0 ? (have - 1) % 2 : -1;
            if (line[4] == ' ' && strncmp(line + 5, "prev", 4) == 0) idx = have > 1 ? (have - 2) % 2 : -1;
            if (idx < 0) {
                printf("echo none\n");
            } else {
                static const char hx2[] = "0123456789abcdef";
                printf("echo %d %zu ", idx, host_echo_len[idx]);
                for (size_t i = 0; i < host_echo_len[idx]; i++) {
                    putchar(hx2[host_echo_buf[idx][i] >> 4]);
                    putchar(hx2[host_echo_buf[idx][i] & 15]);
                }
                putchar('\n');
            }
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "TXFETCH", 7) == 0) {
            /* TXFETCH: the next frame of the firmware's raw CDC write stream
             * (verbatim COBS bytes incl. the 0 delimiters), hex.  The frame
             * bytes are written by whichever task the scheduler ran; metadata
             * lines are produced by the window-start flush only, so TXFETCH
             * no longer flushes (a flush here would split one frame written
             * by a task inside a forced run). */
            if (host_txring_tail >= host_txring_head) {
                printf("txframe none\n");
            } else {
                static const char hx3[] = "0123456789abcdef";
                size_t n = 0;
                printf("txframe ");
                while (host_txring_tail < host_txring_head) {
                    uint8_t v = host_txring[host_txring_tail++ % TXRING_CAP];
                    putchar(hx3[v >> 4]); putchar(hx3[v & 15]);
                    n++;
                    if (v == 0) break;
                }
                printf(" %zu t=%lld\n", n, (long long)host_now_ms());
            }
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "TXRAW", 5) == 0) {
            /* TXRAW: all unread CDC OUT bytes so far (memory only). */
            static const char hx4[] = "0123456789abcdef";
            size_t n = host_txring_head - host_txring_tail;
            printf("txraw %zu ", n);
            while (host_txring_tail < host_txring_head) {
                uint8_t v = host_txring[host_txring_tail++ % TXRING_CAP];
                putchar(hx4[v >> 4]); putchar(hx4[v & 15]);
            }
            putchar('\n');
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "SEQSET") == 0) {
            /* host-only 15R4A-2: place the 16-bit sequence counter (wrap test) */
            host_boot_probe();
            s_seq_counter = 0xFFFD;
            printf("OK seqset counter=%u\n", (unsigned)s_seq_counter);
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "SEQPROBE") == 0) {
            host_boot_probe();
            printf("OK probe\n"); fflush(stdout);
            continue;
        }
        if (strcmp(line, "CTXSEQ") == 0) {
            /* 15R4B-3 host-only: the product stop context's pending seq */
            extern uint32_t host_chain_stop_ctx_seq(void);
            printf("OK ctxseq %u\n", (unsigned)host_chain_stop_ctx_seq());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CTXSTOP") == 0) {
            /* 15R4B-3 host-only: identity fields of the pending product STOP */
            extern const char *host_chain_stop_ctx_field(int which);
            printf("OK ctxstop seq=%u stop_id=%s device_id=%s session_id=%s link_generation=%u\n",
                   (unsigned)host_chain_stop_ctx_seq(),
                   host_chain_stop_ctx_field(0), host_chain_stop_ctx_field(1),
                   host_chain_stop_ctx_field(2),
                   (unsigned)host_chain_stop_ctx_link_generation());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CHAINRESET") == 0) {
            { extern SemaphoreHandle_t host_tx_lock_handle(void); void host_tx_lock_register(SemaphoreHandle_t); host_tx_lock_register(host_tx_lock_handle()); }
            { extern SemaphoreHandle_t host_stop_sem_get_chain(void); void host_stop_sem_register(SemaphoreHandle_t); host_stop_sem_register(host_stop_sem_get_chain()); }
            { extern SemaphoreHandle_t host_stop_lock_get_chain(void); void host_stop_lock_register(SemaphoreHandle_t); host_stop_lock_register(host_stop_lock_get_chain()); }
            host_chain_reset();
            host_hooklog_n = 0;
            host_hooklog_add(90, 0);
            host_cap_obs.step_hook = host_step_hook_impl;
            printf("OK chainreset t=%lld\n", (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "HOOKLOG") == 0) {
            printf("HOOKLOG n=%d\n", host_hooklog_n);
            for (int i = 0; i < host_hooklog_n; i++) {
                printf("HL %d %d %d\n", host_hooklog[i][0], host_hooklog[i][1], host_hooklog[i][2]);
            }
            printf("HOOKEND\n");
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CHAINDUMP") == 0) {
            host_chain_dump();
            continue;
        }
        if (strncmp(line, "CHAINWAKE ", 10) == 0) {
            /* test-driven wake token: the test has already queued a validly
             * signed STOP reply into CDC IN; this only re-arms the firmware's
             * own s_stop_done_sem wake path (the semaphore give itself). */
            SemaphoreHandle_t d = host_stop_done_handle();
            int ok = 0;
            if (d != NULL) {
                host_chain_add(4, 0, 0);
                xSemaphoreGive(d);
                ok = 1;
            }
            printf("OK chainwake %d t=%lld\n", ok, (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CHAINPRESS") == 0) {
            /* real C press logic: usb_link_stop_press() with its own
             * registration and s_stop_sem give (chip-idle handler). */
            int r = host_chain_press_now();
            host_chain_add(2, 3, 0);
            printf("OK chainpress r=%d t=%lld\n", r, (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "CHAIN") == 0) {
            /* combined chip-idle step: touch_down (real C hit test in
             * usb_link_stop_press) then the token give; t recorded once. */
            host_chain_add(0, 1, host_cur_task_id());
            int r = host_chain_press_now();
            if (r) host_chain_add(1, 4, 0);
            printf("OK chain r=%d t=%lld\n", r, (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "TXHOLD") == 0) {
            /* 15R4A-3 host-only fixture: the test owns the TX bus lock for
             * the rest of this window (a foreign writer stalled mid-frame). */
            SemaphoreHandle_t h = host_tx_lock_handle();
            int r = (h != NULL && xSemaphoreTake(h, 0) == pdTRUE) ? 1 : 0;
            printf("OK txhold %d t=%lld\n", r, (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "TXGIVE") == 0) {
            SemaphoreHandle_t h = host_tx_lock_handle();
            if (h != NULL) xSemaphoreGive(h);
            printf("OK txgive t=%lld\n", (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "SEMA") == 0) {
            /* host-only observation: created semaphores (no addresses). */
            int n = host_sem_next < 64 ? host_sem_next : 64;
            for (int i = 0; i < n; i++) {
                host_sem_t *h = &host_sems[i];
                int totw = 0;
                for (int k = 0; k < h->nwaiters && k < 8; k++) totw++;
                printf("SEM %d kind=%d count=%d waiters=%d owner=%d\n", i, h->kind, h->count, totw, h->nwaiters);
            }
            printf("OK sema t=%lld\n", (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "SETTLEOBS ", 10) == 0) {
            /* host-only 15R3 deadline commit observation: the product
             * usb_link_stop_status() settle (no caller holds the lock). */
            int gen = atoi(line + 10);
#if FINDER_SIM_STOP_ENABLED && defined(HOST_RT_HOOKS)
            host_tx_settle_observe(gen);
#else
            /* default-off (SIM_STOP unset) harness variant: the settle
             * observer lives in the SIM-only patch section; report only. */
            (void)gen;
#endif
            printf("OK settleobs t=%lld\n", (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "STOPRECT") == 0) {
            /* the SIM STOP rectangle (finder_stop_interact_t default). */
            printf("OK stoprect x=%d y=%d w=%d h=%d t=%lld\n", FINDER_STOP_BTN_X, FINDER_STOP_BTN_Y, FINDER_STOP_BTN_W, FINDER_STOP_BTN_H, (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "TOUCHCTX ", 9) == 0) {
            /* host-only: a simulated running page in which ONLY the STOP
             * rectangle is hittable (button visible, normal preview page).
             * The hit test and the trigger edge remain the real C
             * finder_stop_touch_update_gated().  Count must be 0 while
             * setting up. */
            int gen = atoi(line + 9);
            int rc = host_touch_ctx_setup(gen);
            { finder_stop_view_t v; finder_stop_view_eval(&host_touch_in, &v);
              printf("OK touchctx rc=%d drawn=%d hit=%d vis=%d shown=%d label=%s t=%lld\n", rc, (int)v.drawn, (int)v.hit_enabled, (int)v.visibility, (int)v.shown_state, v.label ? v.label : "-", (long long)host_now_ms()); }
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "TOUCH ", 6) == 0) {
            /* host-only: one simulated touch sample (count, x, y).  The real
             * C hit test runs inside finder_stop_touch_update_gated. */
            int cnt = 0, x = 0, y = 0;
            int nf = sscanf(line + 6, "%d %d %d", &cnt, &x, &y);
            if (nf < 1) cnt = 0;
            int trig = host_touch_sample(nf >= 1 ? cnt : 0, x, y);
            printf("OK touch trig=%d inside=%d count=%d t=%lld\n", trig, host_touch_res.inside_count, host_touch_res.count, (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "TASKNAMES") == 0) {
            for (int i = 0; i < host_task_count; i++) {
                printf("TASK id=%d prio=%d name=%s state=%d\n", host_tasks[i].id, host_tasks[i].prio,
                       host_tasks[i].name ? host_tasks[i].name : "?", host_tasks[i].state);
            }
            printf("OK tasknames t=%lld\n", (long long)host_now_ms());
            fflush(stdout);
            continue;
        }
        if (strcmp(line, "QUIT") == 0) {
            break;
        }
    }
    return 0;
}
