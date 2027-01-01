/* TouchUI USB link protocol implementation (see usb_link.h). */
#include "usb_link.h"

#include <string.h>
#include <stdio.h>
#include <math.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "nvs_flash.h"
#include "nvs.h"
#include "tinyusb_cdc_acm.h"
#include "mbedtls/md.h"
#include "mbedtls/sha256.h"
#include "cJSON.h"
#include "finder_config.h"
#include "finder_health.h"
#include "finder_link_tx.h"
#include "finder_rx_policy.h"
#include "app_log.h"
#ifdef HOST_RT_HOOKS
/* Host-only wrapper macros (H_TAKE/H_GIVE/H_DELAY) used by this file; the
 * raw-frame harness includes host_rt_hooks.inc before the product source.
 * The firmware build maps them straight to the FreeRTOS primitives. */
#ifndef H_TAKE
#define H_TAKE(s, w) xSemaphoreTake((s), (w))
#endif
#ifndef H_GIVE
#define H_GIVE(s) xSemaphoreGive((s))
#endif
#ifndef H_DELAY
#define H_DELAY(t) vTaskDelay((t))
#endif
#else
#define H_TAKE(s, w) xSemaphoreTake((s), (w))
#define H_GIVE(s) xSemaphoreGive((s))
#define H_DELAY(t) vTaskDelay((t))
#endif

static const char *TAG = FINDER_TAG_LINK;

#define NVS_NS FINDER_NVS_LINK_NS
#define NVS_KEY_DEVICE_ID FINDER_NVS_KEY_DEVICE_ID
#define NVS_KEY_SECRET FINDER_NVS_KEY_SECRET
#define HEADER_LEN 4
#define TAG_LEN 16
#define CRC_LEN 4
#define MAX_FRAME_BODY (600 * 1024)
#define RX_ENCODED_MAX (MAX_FRAME_BODY + 4096)
/* Never spin forever if the host closes the CDC port or stops reading. */
#define SEND_FRAME_TIMEOUT_MS 1500

static link_state_t s_state = LINK_STATE_STARTING;
static char s_pair_code[8] = "";
static char s_device_id[65] = "";
static uint8_t s_secret[32];
static bool s_has_secret = false;
static link_state_cb_t s_state_cb = NULL;
static link_bin_cb_t s_bin_cb = NULL;
static StaticSemaphore_t s_state_lock_storage;
static StaticSemaphore_t s_req_lock_storage;
static StaticSemaphore_t s_resp_sem_storage;
static StaticSemaphore_t s_pending_lock_storage;
static SemaphoreHandle_t s_state_lock = NULL;
static SemaphoreHandle_t s_pending_lock = NULL;
static bool s_tx_resync_needed = false;

/* RX decoder state (link task only; PSRAM buffers allocated once at start). */
static uint8_t *s_rx_encoded = NULL;
static uint8_t *s_rx_decoded = NULL;
static char *s_rx_text = NULL;
static size_t s_rx_encoded_len = 0;

/* Phase 14R1: 17 distinct response buffers preallocated in PSRAM. */
static char *s_resp_buffers[LINK_RESPONSE_SLOTS];
static bool s_resp_pool_inited = false;
static int s_resp_pool_failed = 0;

/* Phase 15R4A-1: every response body copy goes through one bounded helper.
 * The destination capacity (bytes, including the terminating NUL) always
 * comes from the descriptor's real body_cap, never from a pointer.  Returns
 * false when the text does not fit (nothing is truncated into the body). */
static bool resp_body_copy(char *dst, size_t cap, const char *src, size_t src_len)
{
    if (dst == NULL || cap == 0) {
        return false;
    }
    if (src == NULL) {
        dst[0] = '\0';
        return true;
    }
    if (src_len >= cap) {
        return false;   /* no room for all bytes + NUL: never truncate */
    }
    memcpy(dst, src, src_len);
    dst[src_len] = '\0';
    return true;
}

/* Reset a descriptor's visible result: status 0, empty body, no stale text.
 * Safe on a bound descriptor with body_cap > 0. */
static bool resp_clear(link_response_t *r)
{
    if (r == NULL || r->body == NULL || r->body_cap == 0) {
        return false;
    }
    r->status = 0;
    r->body[0] = '\0';
    return true;
}

/* Pending request (single in-flight request at a time). */
static SemaphoreHandle_t s_req_lock = NULL;
static SemaphoreHandle_t s_resp_sem = NULL;
static uint16_t s_pending_seq = 0;
static bool s_pending_active = false;
static uint16_t s_pending_hello_seq = 0;
static link_response_t *s_pending_out = NULL;
static volatile int64_t s_last_rx_ms = 0;
static volatile int64_t s_last_ok_rx_ms = 0;
static volatile int64_t s_last_auth_error_ms = 0;
static volatile bool s_pending_done = false;
static esp_err_t s_pending_status = ESP_OK;   /* 15R4A-1: receive-side outcome */
static uint16_t s_seq_counter = 0;
static uint32_t s_seq_wrap_skip = 0;   /* R4A-2: post-wrap start shift */
static StaticSemaphore_t s_tx_lock_storage;
static SemaphoreHandle_t s_tx_lock = NULL;
#if FINDER_SIM_STOP_ENABLED
#include "finder_obs.h"
static finder_stop_tx_gate_t s_tx_gate;
#endif
static StaticSemaphore_t s_seq_lock_storage;
static SemaphoreHandle_t s_seq_lock = NULL;
static uint16_t s_seq_recent[4] = {0, 0, 0, 0};

#if FINDER_SIM_STOP_ENABLED
static StaticSemaphore_t s_stop_lock_storage;
static StaticSemaphore_t s_stop_sem_storage;
static StaticSemaphore_t s_stop_done_storage;
static SemaphoreHandle_t s_stop_lock = NULL;
static SemaphoreHandle_t s_stop_sem = NULL;
static SemaphoreHandle_t s_stop_done_sem = NULL;
static finder_stop_ctx_t s_stop_ctx;
static finder_stop_press_result_t s_stop_press_last = FINDER_STOP_PRESS_IGNORED;
static uint32_t s_link_generation = 1;
/* Phase 15R2: explicit simulation capability binding state. */
static bool s_cap_stop = false;
static bool s_cap_sync = false;
static uint32_t s_cap_epoch = 0;              /* host transport epoch */
static uint32_t s_cap_declared_epoch = 0;     /* epoch declared in challenge */
static uint32_t s_cap_link_generation = 0;    /* link gen bound */
/* Phase 15R4A-2: bounded in-flight capability challenge record.
 *   cap_state: 0 idle/unbound, 1 queued (seq/materials registered, TX not
 *   started), 2 waiting for the reply (TX done, deadline armed), 3 bound
 *   (validated capability, deadline disarmed), 4 backoff (no challenge in
 *   flight; a new one may be queued after s_cap_next_attempt_ms).
 *   Sequence numbers: the challenge uses ONE seq everywhere: the inner
 *   challenge "seq", the REQ frame header, the in-flight record, the RESP
 *   frame header and the signed echo.  It is allocated once under s_seq_lock
 *   from the shared allocator (which skips it while it is outstanding). */
static uint16_t s_cap_diag_seq = 0;           /* seq of the in-flight challenge (0 = none) */
static int s_cap_state = 0;                   /* FinderSimCapState */
static int64_t s_cap_deadline_ms = 0;         /* monotonic reply deadline (state 2) */
static uint32_t s_cap_try_link_generation = 0;/* link generation of the in-flight try */
static uint16_t s_cap_backoff_step = 0;       /* index into FINDER_SIM_CAP_BACKOFF_MS */
static uint16_t s_cap_retired[4] = {0, 0, 0, 0}; /* recently finished challenge seqs */
static volatile int s_cap_tx_active = 0;      /* challenge TX owned by a thread */
static StaticSemaphore_t s_cap_tx_wake_storage;
static SemaphoreHandle_t s_cap_tx_wake_sem = NULL; /* STOP worker wake-up */
static StaticSemaphore_t s_cap_tx_serial_storage;
static SemaphoreHandle_t s_cap_tx_serial_sem = NULL; /* one challenge TX at a time */
#define FINDER_SIM_CAP_STATE_IDLE    0
#define FINDER_SIM_CAP_STATE_QUEUED  1
#define FINDER_SIM_CAP_STATE_WAIT    2
#define FINDER_SIM_CAP_STATE_BOUND   3
#define FINDER_SIM_CAP_STATE_BACKOFF 4
#define FINDER_SIM_CAP_REPLY_TIMEOUT_MS 3000
#define FINDER_SIM_CAP_TX_IDLE_WAIT_MS 20   /* STOP worker idle poll (challenge TX turn) */
/* Explicit backoff after a failed try (loss / send failure / no capability
 * / invalid or late reply), then a read-only challenge is retried; the long
 * periods keep an old/default relay probed only rarely. */
static const int64_t FINDER_SIM_CAP_BACKOFF_MS[] = {
    2000, 10000, 60000, 120000,
};
static char s_cap_frame_key[FINDER_STOP_ID_BUF] = "";  /* host-made key */
static char s_cap_bound_key[FINDER_STOP_ID_BUF] = ""; /* bound request key */
static char s_cap_nonce[FINDER_STOP_ID_BUF] = "";      /* board challenge */
static uint32_t s_cap_last_crc = 0;           /* repeated-frame filter */
static int s_cap_fail_streak = 0;             /* negotiation backoff */
static int64_t s_cap_next_attempt_ms = 0;     /* last attempt (link task) */
static bool s_sync_req_active = false;
static uint16_t s_sync_req_seq = 0;
static uint32_t s_sync_req_link_generation = 0;
static char s_stop_frame_key[FINDER_STOP_ID_BUF] = "";  /* bound key at press */
static char s_stop_json[768];
static uint8_t s_stop_body[896];
static volatile bool s_stop_active_flag = false;
static StaticTask_t s_stop_task_tcb;
static StackType_t s_stop_task_stack[FINDER_STOP_TASK_STACK_BYTES];
static TaskHandle_t s_stop_task_handle = NULL;
static char s_cap_session_id[FINDER_STOP_SESSION_BUF] = "";

static void usb_link_stop_note_link_down(const char *reason);
static bool sim_cap_hello_session(const char *session_id);
static bool usb_link_stop_handle_response(uint8_t type, uint16_t seq,
                                           bool authenticated,
                                           const char *text);
static void usb_link_stop_settle_locked(void);
static void usb_link_stop_task(void *arg);
#if defined(HOST_RT_HOOKS) && FINDER_SIM_STOP_ENABLED
/* Phase 15R4B-3 host-only observation: the capability reply path inside
 * usb_link_sim_cap_on_resp committed the timeout of a reply that crossed
 * the deadline while it waited for s_stop_lock (or parsed).  Never part of
 * the firmware build; the decision above is product code. */
static void host_fx_note_backoff(uint16_t fx_seq)
{
    extern void host_fx_backoff_hook(uint16_t seq);
    host_fx_backoff_hook(fx_seq);
}
#else
#define host_fx_note_backoff(x) ((void)0)
#endif
static bool usb_link_sim_cap_on_resp(uint8_t type, uint16_t seq,
                                     bool authenticated, const char *text);
static void usb_link_sim_cap_tick(void);
static void usb_link_sim_cap_tx_service(uint32_t timeout_ms);
#endif

#if FINDER_SIM_STOP_ENABLED
static bool cap_seq_is_retired_locked(uint16_t seq);
#endif
#ifdef HOST_RT_HOOKS
/* Host-only observation of the STOP reply path (15R4B-3): stamped at the
 * product's own points, never read by firmware decisions (HOST_RT_HOOKS is
 * compiled out of every firmware build). */
void host_reply_stamp(int id, int arg);
/* Host-only (15R4A-2) observation hooks for the raw-frame harness; no
 * product decision reads them and firmware builds never compile them. */
typedef struct host_cap_obs_s host_cap_obs_t;
struct host_cap_obs_s {
    long cap_tx_attempts;
    int partial_tx;              /* host model: TX bus stalled at half a frame */
    int partial_done_hook;
    void (*partial_done)(void);
    int last_tx_writer;          /* host_cur_task id of the last frame writer */
    int tx_start_in_stop;        /* host model: STOP requested while a frame was half written */
    int tx_stop_after_partial;   /* host model: that STOP frame followed the finished frame */
    long alloc_plain;            /* alloc_seq_ex(false) calls */
    long alloc_plain_avoided;    /* skip iterations caused by a reserved/retired seq */
    long alloc_chal;             /* alloc_seq_ex(true) calls (one per challenge) */
    uint16_t alloc_chal_order[512];
    int alloc_chal_n;
    uint16_t pending_skip;       /* seq skipped: equals the in-flight challenge seq */
    uint16_t pending_skip_retired; /* seq skipped: equals a retired challenge seq */
    int alloc_zero;
    int on_resp_calls;
    int on_resp_noauth;
    int on_resp_ord_slot;        /* ordinary-slot replies delivered after bind */
    int stop_filter_calls;
    int stop_filter_took;
    int cap_on_resp_took;
    int fail_next_cap_tx;
    /* 15R4A-3 plan hooks */
    void (*step_hook)(const char *step, const char *phase);
    int tx_fail_stop_once;
    int tx_fail_stop_armed;
    /* 15R4B-3: capability replies at/after the deadline (counters only) */
    int late_reply_rejected;
    int late_commit_by_resp;
};
host_cap_obs_t host_cap_obs;
void host_cap_obs_reset(void) { memset(&host_cap_obs, 0, sizeof(host_cap_obs)); }
#endif
#ifdef HOST_RT_HOOKS
/* Current host task id (raw-frame harness: host_task_t has an int id; the
 * harness main thread has none = -1; other host harnesses stub it as -1). */
static int host_hook_task_id(void)
{
    extern int host_task_id_of(void);
    return host_task_id_of();
}
#endif
static uint16_t alloc_seq_ex(bool via_challenge);
static uint16_t alloc_seq(void)
{
    return alloc_seq_ex(false);
}
#if FINDER_SIM_STOP_ENABLED
static uint16_t alloc_seq_challenge(void)
{
    return alloc_seq_ex(true);
}
#endif

static uint16_t alloc_seq_ex(bool via_challenge)
{
    if (s_seq_lock == NULL) {
        return 0;
    }
    xSemaphoreTake(s_seq_lock, portMAX_DELAY);
    uint16_t seq = 0;
    /* Phase 15R4A-2: after a counter wrap the starting point shifts forward
     * so a blocked window of consecutive numbers can never make every
     * attempt fail; the scan still walks the full 16-bit ring once. */
    if (s_seq_wrap_skip > 0xFFFFu) {
        s_seq_wrap_skip = 0xFFFFu;
    }
    if ((s_seq_wrap_skip & 0xFFFFu) != 0) {
        s_seq_counter = (uint16_t)(s_seq_counter + (s_seq_wrap_skip & 0xFFFFu));
        s_seq_wrap_skip = 0;
    }
    for (int attempt = 0; attempt < 0xFFFF; attempt++) {
        s_seq_counter++;
        seq = s_seq_counter;
        if (seq == 0) {
            continue;
        }
        bool used = false;
        for (int i = 0; i < 4; i++) {
            if (s_seq_recent[i] == seq) {
                used = true;
            }
        }
        if (used || seq == s_pending_seq || seq == s_pending_hello_seq) {
            continue;
        }
#if FINDER_SIM_STOP_ENABLED
        if (seq == s_stop_ctx.seq) {
            continue;
        }
#endif
        /* Phase 15R4A-2: the in-flight challenge seq and the most recent
         * finished challenge seqs are never handed to another request
         * (HELLO, STOP, ordinary), so a late challenge reply can never
         * alias a current request.  The challenge's own single allocation
         * passes via_challenge = true and skips the plain reserved set.
         * 15R4A-6: SIM-only (the challenge record only exists with
         * FINDER_SIM_STOP_ENABLED; the default build has no challenge). */
#if FINDER_SIM_STOP_ENABLED
        if (!via_challenge) {
            if (seq == s_cap_diag_seq) {
#ifdef HOST_RT_HOOKS
                host_cap_obs.pending_skip = seq;
                host_cap_obs.alloc_plain_avoided++;
#endif
                continue;
            }
            if (cap_seq_is_retired_locked(seq)) {
#ifdef HOST_RT_HOOKS
                host_cap_obs.pending_skip_retired = seq;
                host_cap_obs.alloc_plain_avoided++;
#endif
                continue;
            }
        }
#else
        (void)via_challenge;
#endif
        break;
    }
    if (seq != 0) {
        for (int i = 3; i > 0; i--) {
            s_seq_recent[i] = s_seq_recent[i - 1];
        }
        s_seq_recent[0] = seq;
#ifdef HOST_RT_HOOKS
    } else {
        host_cap_obs.alloc_zero++;
#endif
    }
#ifdef HOST_RT_HOOKS
    if (via_challenge) {
        host_cap_obs.alloc_chal++;
        if (seq != 0 && host_cap_obs.alloc_chal_n < 512) {
            host_cap_obs.alloc_chal_order[host_cap_obs.alloc_chal_n++] = seq;
        }
    } else {
        host_cap_obs.alloc_plain++;
    }
#endif
    xSemaphoreGive(s_seq_lock);
    return seq;
}

typedef struct {
    int64_t frame_start_us;
    int64_t frame_complete_us;
    int32_t cobs_us;
} link_rx_timing_t;

#if FINDER_PERF_DIAG_ENABLED
static volatile int32_t s_perf_lock_wait_us = 0;
static volatile int32_t s_perf_send_us = 0;
static volatile int32_t s_perf_first_rx_us = 0;
static volatile int32_t s_perf_rx_complete_us = 0;
static volatile int32_t s_perf_cobs_us = 0;
static volatile int32_t s_perf_crc_us = 0;
static volatile int32_t s_perf_hmac_us = 0;
static volatile int32_t s_perf_total_us = 0;
static volatile uint16_t s_perf_seq = 0;
static volatile uint8_t s_perf_valid = 0;
static volatile uint8_t s_perf_ok = 0;
/* Phase 14R6-D (R08): bounded per-request timing history for ordinary
 * requests that do not pass a usb_link_perf_t to the UI (camera.get, list,
 * mount, solve, etc.).  Static storage only; no allocation, no secrets. */
typedef struct {
    uint16_t seq;
    uint8_t valid;
    uint8_t ok;
    int32_t lock_wait_us;
    int32_t send_us;
    int32_t first_rx_us;
    int32_t rx_complete_us;
    int32_t cobs_us;
    int32_t crc_us;
    int32_t hmac_us;
    int32_t total_us;
} usb_link_perf_history_t;

static usb_link_perf_history_t s_perf_history[USB_LINK_PERF_HISTORY];
static size_t s_perf_history_next = 0;

/* Phase 14R3 (R08): per-request timing lives under s_pending_lock and is
 * keyed by the non-secret wire sequence number.  Only the request owner
 * copies it out (under s_req_lock still held), so preview/command tasks never
 * read each other's timing.  s_perf_* above is a legacy latest-completed
 * mirror for usb_link_perf_snapshot(). */
static usb_link_perf_t s_pending_perf;
static int64_t s_pending_sent_at_us = 0;
static bool s_pending_first_pending = false;
static bool s_pending_complete_pending = false;

static int32_t perf_clamp_us(int64_t value)
{
    if (value <= 0) {
        return 0;
    }
    if (value > 2000000000LL) {
        return 2000000000;
    }
    return (int32_t)value;
}

static void perf_history_store_locked(const usb_link_perf_t *perf)
{
    if (perf == NULL || perf->seq == 0) {
        return;
    }
    usb_link_perf_history_t *slot = &s_perf_history[s_perf_history_next];
    slot->seq = perf->seq;
    slot->valid = perf->valid;
    slot->ok = perf->ok;
    slot->lock_wait_us = perf->lock_wait_us;
    slot->send_us = perf->send_us;
    slot->first_rx_us = perf->first_rx_us;
    slot->rx_complete_us = perf->rx_complete_us;
    slot->cobs_us = perf->cobs_us;
    slot->crc_us = perf->crc_us;
    slot->hmac_us = perf->hmac_us;
    slot->total_us = perf->total_us;
    s_perf_history_next = (s_perf_history_next + 1) % USB_LINK_PERF_HISTORY;
}

static void perf_publish_locked(const usb_link_perf_t *perf)
{
    if (perf == NULL) {
        return;
    }
    s_perf_lock_wait_us = perf->lock_wait_us;
    s_perf_send_us = perf->send_us;
    s_perf_first_rx_us = perf->first_rx_us;
    s_perf_rx_complete_us = perf->rx_complete_us;
    s_perf_cobs_us = perf->cobs_us;
    s_perf_crc_us = perf->crc_us;
    s_perf_hmac_us = perf->hmac_us;
    s_perf_total_us = perf->total_us;
    s_perf_seq = perf->seq;
    s_perf_valid = perf->valid;
    s_perf_ok = perf->ok;
    perf_history_store_locked(perf);
}

/* Called from handle_payload while s_pending_lock is already held. */
static void perf_note_rx_locked(uint16_t seq, int64_t crc_us, int64_t hmac_us,
                                const link_rx_timing_t *timing)
{
    if (timing == NULL || !s_pending_active || seq != s_pending_seq ||
        s_pending_done) {
        return;
    }
    if (s_pending_first_pending) {
        s_pending_perf.first_rx_us =
            perf_clamp_us(timing->frame_start_us - s_pending_sent_at_us);
        s_pending_first_pending = false;
    }
    if (s_pending_complete_pending) {
        s_pending_perf.rx_complete_us =
            perf_clamp_us(timing->frame_complete_us - s_pending_sent_at_us);
        s_pending_complete_pending = false;
    }
    s_pending_perf.cobs_us = perf_clamp_us(timing->cobs_us);
    s_pending_perf.crc_us = perf_clamp_us((int64_t)s_pending_perf.crc_us + crc_us);
    s_pending_perf.hmac_us = perf_clamp_us((int64_t)s_pending_perf.hmac_us + hmac_us);
}
#endif

void usb_link_perf_snapshot(usb_link_perf_t *out)
{
    if (out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
#if FINDER_PERF_DIAG_ENABLED
    bool locked = false;
    if (s_pending_lock != NULL) {
        xSemaphoreTake(s_pending_lock, portMAX_DELAY);
        locked = true;
    }
    out->lock_wait_us = s_perf_lock_wait_us;
    out->send_us = s_perf_send_us;
    out->first_rx_us = s_perf_first_rx_us;
    out->rx_complete_us = s_perf_rx_complete_us;
    out->cobs_us = s_perf_cobs_us;
    out->crc_us = s_perf_crc_us;
    out->hmac_us = s_perf_hmac_us;
    out->total_us = s_perf_total_us;
    out->seq = s_perf_seq;
    out->valid = s_perf_valid;
    out->ok = s_perf_ok;
    if (locked) {
        xSemaphoreGive(s_pending_lock);
    }
#endif
}

size_t usb_link_perf_history_snapshot(usb_link_perf_history_entry_t *out,
                                      size_t max_entries,
                                      uint16_t *last_seq)
{
    if (out != NULL && max_entries > 0) {
        memset(out, 0, max_entries * sizeof(*out));
    }
    if (last_seq != NULL) {
        *last_seq = 0;
    }
#if !FINDER_PERF_DIAG_ENABLED
    /* Timing fields stay zero in the default build; only the sequence
     * numbering is shared so the diagnostic snapshot stays non-secret. */
    return 0;
#else
    if (s_pending_lock == NULL) {
        return 0;
    }
    /* Only valid entries are copied and counted.  Return the number written
     * (bounded by max_entries) and the newest seq, matching the header. */
    size_t count = 0;
    uint16_t latest = 0;
    xSemaphoreTake(s_pending_lock, portMAX_DELAY);
    for (size_t i = 0; i < USB_LINK_PERF_HISTORY; i++) {
        /* Oldest-to-newest from the ring; empty slots are valid == 0 and
         * seq == 0 and are never copied. */
        size_t index = (s_perf_history_next + i) % USB_LINK_PERF_HISTORY;
        const usb_link_perf_history_t *slot = &s_perf_history[index];
        if (slot->valid == 0 || slot->seq == 0) {
            continue;
        }
        latest = slot->seq;
        if (out == NULL || count >= max_entries) {
            continue;
        }
        usb_link_perf_history_entry_t *dst = &out[count];
        dst->seq = slot->seq;
        dst->ok = slot->ok;
        dst->lock_wait_us = slot->lock_wait_us;
        dst->send_us = slot->send_us;
        dst->first_rx_us = slot->first_rx_us;
        dst->rx_complete_us = slot->rx_complete_us;
        dst->cobs_us = slot->cobs_us;
        dst->crc_us = slot->crc_us;
        dst->hmac_us = slot->hmac_us;
        dst->total_us = slot->total_us;
        count++;
    }
    xSemaphoreGive(s_pending_lock);
    if (last_seq != NULL) {
        *last_seq = latest;
    }
    return count;
#endif
}

/* ---- frame primitives ---- */

static uint32_t crc32_ieee(const uint8_t *data, size_t len)
{
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int bit = 0; bit < 8; bit++) {
            crc = (crc >> 1) ^ (0xEDB88320u & (uint32_t)-(int32_t)(crc & 1u));
        }
    }
    return ~crc;
}

static size_t cobs_encode(const uint8_t *in, size_t len, uint8_t *out)
{
    size_t read_index = 0, write_index = 1, code_index = 0;
    uint8_t code = 1;
    while (read_index < len) {
        if (in[read_index] == 0) {
            out[code_index] = code;
            code_index = write_index++;
            code = 1;
            read_index++;
        } else {
            out[write_index++] = in[read_index++];
            code++;
            if (code == 0xFF) {
                out[code_index] = code;
                code_index = write_index++;
                code = 1;
            }
        }
    }
    out[code_index] = code;
    return write_index;
}

static int cobs_decode(const uint8_t *in, size_t len, uint8_t *out, size_t *out_len)
{
    size_t read_index = 0, write_index = 0;
    while (read_index < len) {
        uint8_t code = in[read_index++];
        if (code == 0) {
            return -1;
        }
        for (uint8_t i = 1; i < code; i++) {
            if (read_index >= len) {
                return -1;
            }
            if (write_index >= *out_len) {
                return -1;
            }
            out[write_index++] = in[read_index++];
        }
        if (code < 0xFF && read_index < len) {
            if (write_index >= *out_len) {
                return -1;
            }
            out[write_index++] = 0;
        }
    }
    *out_len = write_index;
    return 0;
}

static int hmac_tag(const uint8_t *data, size_t len, uint8_t tag[TAG_LEN])
{
    /* Stack-only HMAC-SHA256 (no heap allocation): mbedtls_md_setup uses the
     * internal heap, which can be nearly exhausted by the UI on real
     * hardware.  A failed HMAC must never leave an uninitialized tag. */
    uint8_t key_block[64];
    uint8_t pads[64];
    uint8_t inner[32];
    uint8_t digest[32];
    mbedtls_sha256_context ctx;
    memset(key_block, 0, sizeof(key_block));
    memcpy(key_block, s_secret, sizeof(s_secret));
    for (size_t i = 0; i < sizeof(key_block); i++) {
        pads[i] = (uint8_t)(key_block[i] ^ 0x36);
    }
    mbedtls_sha256_init(&ctx);
    int rc = mbedtls_sha256_starts(&ctx, 0);
    if (rc == 0) rc = mbedtls_sha256_update(&ctx, pads, sizeof(pads));
    if (rc == 0) rc = mbedtls_sha256_update(&ctx, data, len);
    if (rc == 0) rc = mbedtls_sha256_finish(&ctx, inner);
    mbedtls_sha256_free(&ctx);
    if (rc == 0) {
        for (size_t i = 0; i < sizeof(key_block); i++) {
            pads[i] = (uint8_t)(key_block[i] ^ 0x5c);
        }
        mbedtls_sha256_init(&ctx);
        rc = mbedtls_sha256_starts(&ctx, 0);
        if (rc == 0) rc = mbedtls_sha256_update(&ctx, pads, sizeof(pads));
        if (rc == 0) rc = mbedtls_sha256_update(&ctx, inner, sizeof(inner));
        if (rc == 0) rc = mbedtls_sha256_finish(&ctx, digest);
        mbedtls_sha256_free(&ctx);
    }
    if (rc != 0) {
        ESP_LOGE(TAG, "auth tag compute failed rc=%d", rc);
        memset(digest, 0, sizeof(digest));
    }
    memcpy(tag, digest, TAG_LEN);
    memset(key_block, 0, sizeof(key_block));
    memset(pads, 0, sizeof(pads));
    memset(inner, 0, sizeof(inner));
    memset(digest, 0, sizeof(digest));
    return rc;
}

static void put_u16(uint8_t *p, uint16_t v) { p[0] = v & 0xFF; p[1] = v >> 8; }
static void put_u32(uint8_t *p, uint32_t v)
{
    p[0] = v & 0xFF; p[1] = (v >> 8) & 0xFF; p[2] = (v >> 16) & 0xFF; p[3] = v >> 24;
}
static uint16_t get_u16(const uint8_t *p) { return (uint16_t)p[0] | ((uint16_t)p[1] << 8); }
static uint32_t get_u32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

/* Send one wire frame (payload = header+body+[tag]+crc) over CDC-ACM. */
static bool queue_resync_delimiter(int64_t deadline_us)
{
    const uint8_t zero = 0;
    while (true) {
        if (tinyusb_cdcacm_write_queue(TINYUSB_CDC_ACM_0, &zero, 1) > 0) {
            return true;
        }
        if (esp_timer_get_time() >= deadline_us) {
            return false;
        }
        tinyusb_cdcacm_write_flush(TINYUSB_CDC_ACM_0, pdMS_TO_TICKS(20));
        H_DELAY(pdMS_TO_TICKS(1));
    }
}

static void tx_release(bool priority)
{
#ifdef HOST_RT_HOOKS
    if (host_cap_obs.step_hook != NULL) host_cap_obs.step_hook(priority ? "tx_prio_release" : "tx_ord_release", "release");
#endif
#if FINDER_SIM_STOP_ENABLED
    if (priority) {
        finder_stop_tx_complete_priority(&s_tx_gate);
    }
#else
    (void)priority;
#endif
    if (s_tx_lock != NULL) {
        xSemaphoreGive(s_tx_lock);
    }
}

#if defined(HOST_RT_HOOKS) && !FINDER_SIM_STOP_ENABLED
/* Host-call model without the SIM capacity shim: no runtime capacity probe;
 * the observation counters below stay at zero. */
size_t host_resp_cap_override = 0;
size_t host_cap_resp_cap_override = 0;
int host_cap_bound_verdict = -1;
int host_capdbg = 0;
int host_cap_resp_guard_dirty = -1;
long host_ordinary_resp_completed = 0;
long host_ordinary_resp_with_pending = 0;
long host_stop_resp_applied = 0;
long host_stop_route_hits = 0;
#endif
#if defined(HOST_RT_HOOKS) && FINDER_SIM_STOP_ENABLED
/* Test-only capacity probe (host harness): runtime-size every response
 * buffer and detect writes past its object.  Default 0 = real firmware
 * constants/macros.  Never part of the firmware build.  (The capacity
 * shim and the SIM-only harness hooks below need the raw-frame host
 * scheduler; a non-SIM harness build links without them.) */
size_t host_resp_cap_override = 0;      /* pool slot / s_rx_text cap (+4 canary) */
size_t host_cap_resp_cap_override = 0;  /* reserved response body cap (+4 canary; unused) */
int host_cap_bound_verdict = -1;        /* last cap_on_resp bound_ok (observation) */
int host_capdbg = 0;
int host_cap_resp_guard_dirty = -1;     /* reserved body canary probe (unused: -1) */

/* ====================================================================
 * 15R4A-1 host-only capacity test shim (never in firmware; under
 * HOST_RT_HOOKS and the SIM build).  It provides an in-memory guarded
 * copy-layer driver and a host-test request driver around the REAL
 * firmware code (usb_link_request, handle_payload, response_bind).  No
 * product logic lives here: only firmware functions are called.
 * ==================================================================== */
#if FINDER_SIM_STOP_ENABLED
/* Forward declarations: the host-only driver below calls firmware functions
 * defined later in this file. */
static void handle_payload(const uint8_t *payload, size_t len, const link_rx_timing_t *timing);
size_t host_cap_manual_unframed_len = 0;   /* 15R4A-1: >0 = frames were a plain RESP JSON text */
void usb_link_host_set_blocking(bool enabled);
void host_cap_fail_slot(int slot_at_boot);
void host_cap_restore_slot(int slot_at_boot);
static unsigned char *host_pool_withdrawn[LINK_RESPONSE_SLOTS];
void host_cap_fail_slot(int slot_at_boot)
{
    if (slot_at_boot < 0 || slot_at_boot >= LINK_RESPONSE_SLOTS) return;
    if (s_resp_buffers[slot_at_boot] != NULL) {
        host_pool_withdrawn[slot_at_boot] = (unsigned char *)s_resp_buffers[slot_at_boot];
        s_resp_buffers[slot_at_boot] = NULL;
    }
}
void host_cap_restore_slot(int slot_at_boot)
{
    if (slot_at_boot < 0 || slot_at_boot >= LINK_RESPONSE_SLOTS) return;
    if (s_resp_buffers[slot_at_boot] == NULL && host_pool_withdrawn[slot_at_boot] != NULL) {
        s_resp_buffers[slot_at_boot] = (char *)host_pool_withdrawn[slot_at_boot];
        host_pool_withdrawn[slot_at_boot] = NULL;
    }
}
#define HOST_GB_FRONT 32
#define HOST_GB_BACK  64
typedef struct {
    unsigned char *raw;
    size_t cap;          /* usable bytes including NUL */
    int in_use;
} host_gbuf_t;
static host_gbuf_t host_gbufs[8];

const char *host_cap_manual_body(int idx, size_t *len_out)
{
    if (len_out != NULL) *len_out = 0;
    if (idx < 0 || idx >= 8 || !host_gbufs[idx].in_use || host_gbufs[idx].raw == NULL) return "";
    const char *b = (const char *)(host_gbufs[idx].raw + HOST_GB_FRONT);
    size_t n = strlen(b);
    if (n > host_gbufs[idx].cap - 1) n = host_gbufs[idx].cap - 1;
    if (len_out != NULL) *len_out = n;
    return b;
}
void host_cap_manual_free(int idx)
{
    if (idx < 0 || idx >= 8 || !host_gbufs[idx].in_use) return;
    free(host_gbufs[idx].raw);
    host_gbufs[idx].raw = NULL;
    host_gbufs[idx].in_use = 0;
}

/* One guarded copy-layer trial: the pending descriptor points at a host
 * guarded buffer of exactly `cap` usable bytes (front/back canaries); the
 * real handle_payload consumes the frame selected by `frame_sel` from the
 * captured RX text.  Returns the firmware outcome for the test. */
bool host_cap_manual_resp(const uint8_t *frame_payload, size_t frame_len,
                          size_t cap, uint16_t seq,
                          int *out_err, int *out_status, size_t *out_len,
                          int *out_front_ok, int *out_back_ok,
                          int *out_used)
{
    if (out_used != NULL) *out_used = -1;
    if (frame_payload == NULL || frame_len == 0) return false;
    char *frame = (char *)malloc(frame_len + 1);
    if (frame == NULL) return false;
    memcpy(frame, frame_payload, frame_len);
    frame[frame_len] = '\0';
    host_cap_manual_unframed_len = frame[0] == '{' ? frame_len : 0;
    int idx = -1;
    for (int i = 0; i < 8; i++) {
        if (!host_gbufs[i].in_use) { idx = i; break; }
    }
    if (idx < 0 || cap == 0 || cap > 40000) {
        free(frame);
        if (out_err != NULL) *out_err = -100;
        return false;
    }
    size_t raw_sz = HOST_GB_FRONT + cap + HOST_GB_BACK;
    unsigned char *raw = (unsigned char *)malloc(raw_sz);
    if (raw == NULL) {
        free(frame);
        if (out_err != NULL) *out_err = -101;
        return false;
    }
    unsigned char pat = (unsigned char)(0xA0 + idx);
    memset(raw, pat, raw_sz);
    unsigned char *body = raw + HOST_GB_FRONT;
    body[0] = '\0';
    host_gbufs[idx].raw = raw;
    host_gbufs[idx].cap = cap;
    host_gbufs[idx].in_use = 1;

    /* The RX text buffer is allocated by usb_link_start(); handle_payload
     * uses it directly.  When the harness runs before start (no task yet)
     * the caller must have called BOOT first. */
    char *saved_rx = s_rx_text;
    if (s_rx_text == NULL) return false;
    bool ok_path = (s_rx_text != NULL);
    char *saved_text = s_rx_text;

    link_response_t d;
    d.status = 0;
    d.body = (char *)body;
    d.body_cap = cap;
    int err = -102;
    if (ok_path) {
        s_pending_out = &d;
        s_pending_seq = seq;
        s_pending_active = true;
        s_pending_status = ESP_OK;
        usb_link_host_set_blocking(false);
        handle_payload((const uint8_t *)frame, frame_len, NULL);
        usb_link_host_set_blocking(true);
        err = (int)s_pending_status;
        s_pending_active = false;
        s_pending_out = NULL;
        s_pending_seq = 0;
        host_cap_manual_unframed_len = 0;
    }
    (void)saved_text; (void)saved_rx;
    free(frame);
    if (out_err != NULL) *out_err = err;
    if (out_status != NULL) *out_status = d.status;
    /* host harness only: the host descriptor is a stack object that an
     * earlier GMANUAL already replaced with the pool slot (real firmware
     * descriptors are persistent structs).  Never let the harness read a
     * strlen over the slot's full 16384-byte capacity when the outcome was
     * an error without a NUL in the written bytes: report the length the
     * firmware wrote (bounded by the guarded host buffer when it is still
     * the descriptor's body). */
    if (out_len != NULL) {
        size_t rlen = 0;
        if (d.body != NULL) {
            if (d.body == body) {
                rlen = strlen(d.body);
            } else {
                size_t lim = 0;
                while (lim < (size_t)LINK_RESP_BODY_MAX - 1 && d.body[lim] != '\0') lim++;
                rlen = lim;
            }
        }
        *out_len = rlen;
    }
    if (out_front_ok != NULL) {
        int ok = 1;
        for (int i = 0; i < HOST_GB_FRONT; i++) if (raw[i] != pat) ok = 0;
        *out_front_ok = ok;
    }
    if (out_back_ok != NULL) {
        int ok = 1;
        for (int i = 0; i < HOST_GB_BACK; i++) if (raw[HOST_GB_FRONT + cap + i] != pat) ok = 0;
        *out_back_ok = ok;
    }
    if (out_used != NULL) *out_used = idx;
    return true;
}

/* Host-only: the firmware refresh_overlay() parse rules applied to a body
 * returned by the reply path (32-target contract).  Returns target count
 * folded by the firmware (n <= 32), total array items, and whether the
 * body is a JSON object with a "targets" array. */
void host_overlay_parse(const char *body, int *out_n, int *out_total,
                        int *out_valid_targets, int *out_reshaped)
{
    int n = 0, total = 0, good = 0, reshaped = 0;
    if (out_n) *out_n = 0;
    if (out_total) *out_total = 0;
    if (out_valid_targets) *out_valid_targets = 0;
    if (out_reshaped) *out_reshaped = 0;
    cJSON *root = (body != NULL) ? cJSON_Parse(body) : NULL;
    if (root != NULL && cJSON_IsObject(root)) {
        /* firmware: result_of(root) = root["result"] object; targets inside */
        const cJSON *res = cJSON_GetObjectItem(root, "result");
        const cJSON *targets = cJSON_IsObject(res) ? cJSON_GetObjectItem(res, "targets") : NULL;
        if (res == NULL) { const cJSON *direct = cJSON_GetObjectItem(root, "targets"); if (direct != NULL) { targets = direct; reshaped = 1; } }
        if (cJSON_IsArray(targets)) {
            total = cJSON_GetArraySize(targets);
            for (int i = 0; i < total && n < 32; i++) {
                const cJSON *item = cJSON_GetArrayItem(targets, i);
                const cJSON *name = cJSON_GetObjectItem(item, "name");
                const cJSON *pixel = cJSON_GetObjectItem(item, "pixel");
                const cJSON *px = pixel ? cJSON_GetObjectItem(pixel, "x") : NULL;
                const cJSON *py = pixel ? cJSON_GetObjectItem(pixel, "y") : NULL;
                if (!cJSON_IsString(name) || !cJSON_IsNumber(px) || !cJSON_IsNumber(py)) continue;
                n++;
            }
            good = n;
        }
    }
    if (root != NULL) cJSON_Delete(root);
    if (out_n) *out_n = n;
    if (out_total) *out_total = total;
    if (out_valid_targets) *out_valid_targets = good;
    if (out_reshaped) *out_reshaped = reshaped;
}

/* ---- host-test request driver: calls the REAL usb_link_request -------- */
static volatile int host_req_phase = 0;     /* 1 pending, 2 done */
static volatile int host_req_wait_enter = 0;   /* R4A-1: wait enter/exit counters */
static volatile int host_req_wait_exit = 0;
static link_response_t host_req_desc_after;   /* caller copy right after return */
static esp_err_t host_req_err = ESP_OK;
static link_response_t host_req_desc;
static int host_req_cap = 0;
static unsigned char *host_req_raw = NULL;
static unsigned char host_req_pat = 0;
static char host_req_path[256];
static char *host_req_prefill = NULL;
static int host_req_slot = -1;
static int host_req_unbound = 0;

static void host_req_worker(void *arg)
{
    (void)arg;
    link_response_t d;
    if (host_req_unbound) {
        /* unbound descriptor: body_cap 0 (capacity never inferred) */
        d.status = 0;
        d.body = (char *)"stale";
        d.body_cap = 0;
        static char guard[8] = "STALE!!";
        d.body = guard;
        host_req_err = usb_link_request("GET", host_req_path, NULL, NULL, false, &d, 300, NULL);
        host_req_desc = d;
        host_req_phase = 2;
        return;
    }
    bool bound = usb_link_response_bind(&d, host_req_slot);
    if (!bound) {
        host_req_err = ESP_ERR_INVALID_STATE;
        host_req_desc.status = -99;
        host_req_phase = 2;
        return;
    }
    if (host_req_cap > 0) {
        size_t raw_sz = HOST_GB_FRONT + (size_t)host_req_cap + HOST_GB_BACK;
        host_req_raw = (unsigned char *)malloc(raw_sz);
        if (host_req_raw != NULL) {
            host_req_pat = 0x5C;
            memset(host_req_raw, host_req_pat, raw_sz);
            d.body = (char *)(host_req_raw + HOST_GB_FRONT);
            d.body_cap = (size_t)host_req_cap;
        }
    }
    if (host_req_prefill != NULL && d.body_cap > 0) {
        size_t plen = strlen(host_req_prefill);
        if (plen >= d.body_cap) plen = d.body_cap - 1;
        memcpy(d.body, host_req_prefill, plen);
        d.body[plen] = '\0';
        d.status = 299;
    }
    host_req_desc = d;
    host_req_phase = 1;
    host_req_wait_enter++;
    host_req_err = usb_link_request("GET", host_req_path, NULL, NULL, false, &host_req_desc,
                                    300, NULL);
    host_req_wait_exit++;
    host_req_desc_after = host_req_desc;
    host_req_phase = 2;
}

const char *host_req_get(bool *ok)
{
    /* Must be called while no firmware task is running (after park). */
    static const char hx5[] = "0123456789abcdef";
    static char out[70000];
    if (ok != NULL) *ok = false;
    const char *body = host_req_desc.body != NULL ? host_req_desc.body : "";
    size_t n = strlen(body);
    if (n > 40000) n = 40000;
    int fo = 1, bo = 1;
    if (host_req_raw != NULL) {
        for (int i = 0; i < HOST_GB_FRONT; i++) if (host_req_raw[i] != host_req_pat) fo = 0;
        for (int i = 0; i < HOST_GB_BACK; i++) if (host_req_raw[HOST_GB_FRONT + (size_t)host_req_cap + i] != host_req_pat) bo = 0;
    }
    int n0 = snprintf(out, sizeof(out),
                      "req err=%d status=%d cap=%zu len=%zu front=%d back=%d phase=%d bound=%d raw=%d wents=%d wexit=%d after_status=%d after_first=%02x body_hex=",
                      (int)host_req_err, host_req_desc.status, host_req_desc.body_cap, n,
                      fo, bo, host_req_phase, (int)(host_req_desc.body != NULL) ? 1 : 0,
                      host_req_raw != NULL ? 1 : 0, host_req_wait_enter, host_req_wait_exit,
                      (int)host_req_desc_after.status,
                      (host_req_desc_after.body != NULL) ? (int)(unsigned char)host_req_desc_after.body[0] : 0xff);
    for (size_t i = 0; i < n; i++) {
        out[n0++] = hx5[((unsigned char)body[i]) >> 4];
        out[n0++] = hx5[((unsigned char)body[i]) & 15];
    }
    out[n0++] = '\n';
    out[n0] = 0;
    if (ok != NULL) *ok = true;
    return out;
}
void host_req_cleanup(void)
{
    free(host_req_raw);
    host_req_raw = NULL;
    host_req_phase = 0;
    host_req_desc.body = NULL;
    host_req_desc.body_cap = 0;
    host_req_desc.status = 0;
    host_req_wait_enter = 0;
    host_req_wait_exit = 0;
    host_req_desc_after.body = NULL;
    host_req_desc_after.body_cap = 0;
    host_req_desc_after.status = 0;
}

/* ---- pure host-only copy-layer probe (no firmware state touched) -------
 * GBUF <cap> <src_len> <ch>: allocates a guarded destination of exactly
 * `cap` usable bytes (32-byte front and 64-byte back canaries) and a source
 * of `src_len` bytes (not NUL-terminated in the middle: the source is filled
 * with ch, and the byte right after src_len is a sentinel).  Calls the
 * firmware's static resp_body_copy() with (dst, cap, src, src_len) and
 * reports the return, NUL termination, content and canary integrity. */
void host_cap_gbuf(size_t cap, size_t src_len, unsigned ch,
                   int *out_ok, int *out_front, int *out_back,
                   int *out_nul, int *out_content, size_t *out_written)
{
    int ok = 0, fo = 1, bo = 1, nul = 0, content = 0;
    size_t written = 0;
    if (cap > 60000 || src_len > 60000) { goto done; }
    unsigned char *raw = (unsigned char *)malloc(32 + cap + 64);
    unsigned char *src = (unsigned char *)malloc(src_len + 2);
    if (raw == NULL || src == NULL) { free(raw); free(src); goto done; }
    unsigned char pat = 0x7E;
    memset(raw, pat, 32 + cap + 64);
    char *dst = (char *)(raw + 32);
    memset(dst, 0x55, cap);              /* pre-fill with junk */
    for (size_t i = 0; i < src_len; i++) src[i] = (unsigned char)(ch & 0x7f);
    src[src_len] = 0xEE;                 /* sentinel: must not be read */
    src[src_len + 1] = 0;
    ok = resp_body_copy(dst, cap, (const char *)src, src_len) ? 1 : 0;
    for (int i = 0; i < 32; i++) if (raw[i] != pat) fo = 0;
    for (int i = 0; i < 64; i++) if (raw[32 + cap + i] != pat) bo = 0;
    nul = (ok && cap > 0 && dst[src_len] == '\0') ? 1 : 0;   /* only meaningful when accepted */
    content = 1;
    if (ok) {
        for (size_t i = 0; i < src_len; i++) if ((unsigned char)dst[i] != (unsigned char)(ch & 0x7f)) content = 0;
        written = src_len;
    }
    free(raw);
    free(src);
done:
    if (out_ok) *out_ok = ok; if (out_front) *out_front = fo; if (out_back) *out_back = bo;
    if (out_nul) *out_nul = nul; if (out_content) *out_content = content; if (out_written) *out_written = written;
}
#endif
/* 15R4A-2 honesty counters (host-only observation, monotonic):
 *   ordinary_resp_completed - ordinary (non-capability, non-STOP) reply
 *     consumed and s_resp_sem given for the pending request;
 *   ordinary_resp_with_pending - of those, how many completed while a
 *     request was pending (s_pending_active);
 *   stop_resp_applied - STOP replies routed to the STOP handler that took a
 *     response decision (finder_stop_apply_response != IGNORED);
 *   stop_route_hits - STOP replies matched to the active STOP by seq. */
long host_ordinary_resp_completed = 0;
long host_ordinary_resp_with_pending = 0;
long host_stop_resp_applied = 0;
long host_stop_route_hits = 0;
/* The raw-frame harness TU declares host_task_t (with an int id field)
 * and host_cur_task before including this file (HOST_RT_CAP_SNAPSHOT). */
#endif

static finder_tx_result_t send_frame_ex(uint8_t type, uint16_t seq, uint8_t flags,
                                        const uint8_t *body, size_t body_len,
                                        bool authenticate, bool priority,
                                        bool cap_tx);
static finder_tx_result_t send_frame(uint8_t type, uint16_t seq, uint8_t flags,
                                     const uint8_t *body, size_t body_len,
                                     bool authenticate, bool priority)
{
    return send_frame_ex(type, seq, flags, body, body_len, authenticate,
                         priority, false);
}

static finder_tx_result_t send_frame_ex(uint8_t type, uint16_t seq, uint8_t flags,
                                        const uint8_t *body, size_t body_len,
                                        bool authenticate, bool priority,
                                        bool cap_tx)
{
    if (s_tx_lock == NULL) {
        return FINDER_TX_ERR_NO_MEM;
    }
#if FINDER_SIM_STOP_ENABLED
    if (priority) {
        /* Priority STOP: records its request first, then waits for the
         * current writer (a half-written COBS frame finishes intact); no
         * other frame can start while the priority request is pending. */
        finder_stop_tx_request_priority(&s_tx_gate);
#if defined(HOST_RT_HOOKS)
        { extern void host_tx_lock_busy_hook(int priority); host_tx_lock_busy_hook(1); }
        { extern void host_tx_priority_wait_hook(void); host_tx_priority_wait_hook(); }
        #ifdef HOST_RT_HOOKS
        if (host_cap_obs.step_hook != NULL) host_cap_obs.step_hook("tx_prio", "enter");
        #endif
#endif
        xSemaphoreTake(s_tx_lock, portMAX_DELAY);
#if defined(HOST_RT_HOOKS)
        if (host_cap_obs.step_hook != NULL) host_cap_obs.step_hook("tx_prio", "leave");
#endif
    } else {
        /* Keep polling until this ordinary frame owns the mutex.  While a
         * priority STOP is pending, never start a new frame and never exit
         * the loop without the lock (which would allow a concurrent write).
         * The challenge TX is an ordinary frame too: it only starts when no
         * STOP is pending and no other frame is being written, so a COBS
         * frame is never interleaved and STOP keeps its turn. */
        (void)cap_tx;
        while (true) {
            if (!finder_stop_tx_ordinary_allowed(&s_tx_gate)) {
                vTaskDelay(pdMS_TO_TICKS(1));
                continue;
            }
            if (xSemaphoreTake(s_tx_lock, 0) == pdTRUE) {
                #ifdef HOST_RT_HOOKS
                if (host_cap_obs.step_hook != NULL) host_cap_obs.step_hook(cap_tx ? "tx_cap_lock" : "tx_ord_lock", "lock_ok");
                #endif
                break;
            }
#if defined(HOST_RT_HOOKS)
            { extern void host_tx_note_tag(const char *tag); host_tx_note_tag(cap_tx ? "cap" : "ordinary-req"); }
            {
                /* host-only fault injection (PHASE15R4A_FAIL_CAP_TX): the
                 * TX bus stays held, the bounded gate attempt fails */
                extern int host_cap_tx_fault_consume(int *out);
                if (cap_tx && host_cap_tx_fault_consume(NULL)) {
                    return FINDER_TX_ERR_TIMEOUT;
                }
                if (cap_tx && host_cap_obs.cap_tx_attempts == 0 &&
                    host_cap_obs.partial_tx) {
                    /* host-only: first bounded attempt of the challenge TX
                     * fails (the TX bus did not become free in time) */
                    host_cap_obs.cap_tx_attempts = 1;
                    return FINDER_TX_ERR_TIMEOUT;
                }
                if (cap_tx) host_cap_obs.cap_tx_attempts++;
            }
#endif
            vTaskDelay(pdMS_TO_TICKS(1));
        }
    }
#else
    (void)priority;
    (void)cap_tx;
    xSemaphoreTake(s_tx_lock, portMAX_DELAY);
#endif
    size_t raw_len = HEADER_LEN + body_len + (authenticate ? TAG_LEN : 0) + CRC_LEN;
    size_t encoded_cap = raw_len + raw_len / 254 + 8;
    uint8_t *raw = malloc(raw_len);
    uint8_t *encoded = malloc(encoded_cap);
    if (raw == NULL || encoded == NULL) {
        finder_health_note_alloc_failure();
        ESP_LOGE(TAG, "send_frame out of memory");
        free(raw); free(encoded);
        tx_release(priority);
        return FINDER_TX_ERR_NO_MEM;
    }
    raw[0] = type;
    put_u16(raw + 1, seq);
    raw[3] = flags | (authenticate ? LINK_FLAG_AUTH : 0);
    if (body_len) {
        memcpy(raw + HEADER_LEN, body, body_len);
    }
    size_t signed_len = HEADER_LEN + body_len;
    if (authenticate) {
        int tag_rc = hmac_tag(raw, signed_len, raw + signed_len);
        if (tag_rc != 0) {
            /* R10: authentication failure must abort, never send a zero tag. */
            ESP_LOGW(TAG, "send_frame auth failed type=%u rc=%d", (unsigned)type, tag_rc);
            memset(raw, 0, raw_len);
            free(raw); free(encoded);
            tx_release(priority);
            return FINDER_TX_ERR_AUTH;
        }
        signed_len += TAG_LEN;
    }
    put_u32(raw + signed_len, crc32_ieee(raw, signed_len));
    size_t encoded_len = cobs_encode(raw, raw_len, encoded);
    if (encoded_len == 0 || encoded_len >= encoded_cap) {
        ESP_LOGW(TAG, "send_frame encode failed type=%u len=%u cap=%u",
                 (unsigned)type, (unsigned)encoded_len, (unsigned)encoded_cap);
        memset(raw, 0, raw_len);
        free(raw); free(encoded);
        tx_release(priority);
        return FINDER_TX_ERR_ENCODE;
    }
    encoded[encoded_len++] = 0;

    int64_t deadline_us = esp_timer_get_time() + (int64_t)SEND_FRAME_TIMEOUT_MS * 1000;
    if (s_tx_resync_needed) {
        if (!queue_resync_delimiter(deadline_us)) {
            ESP_LOGW(TAG, "send_frame resync timeout type=%u", (unsigned)type);
            free(raw); free(encoded);
            tx_release(priority);
            return FINDER_TX_ERR_TIMEOUT;
        }
        s_tx_resync_needed = false;
    }
    size_t offset = 0;
    bool timed_out = false;
    esp_err_t flush_err = ESP_OK;
    while (offset < encoded_len) {
        if (esp_timer_get_time() >= deadline_us) {
            timed_out = true;
            break;
        }
        size_t chunk = encoded_len - offset;
        if (chunk > 512) {
            chunk = 512;
        }
#ifdef HOST_RT_HOOKS
        if (offset == 0 && host_cap_obs.partial_tx && !host_cap_obs.partial_done_hook) {
            /* host model (15R4A-2): the TX bus stalls after the first half
             * of this COBS frame; the writer holds s_tx_lock and keeps
             * trying (bounded by SEND_FRAME_TIMEOUT_MS) until the fixture
             * releases the bus. */
            chunk = chunk / 2 > 0 ? chunk / 2 : chunk;
            host_cap_obs.partial_tx = 0;
            host_cap_obs.partial_done_hook = 1;
            host_cap_obs.last_tx_writer = host_hook_task_id();
        }
#endif
        size_t queued = tinyusb_cdcacm_write_queue(TINYUSB_CDC_ACM_0, encoded + offset, chunk);
        if (queued == 0) {
            if (esp_timer_get_time() >= deadline_us) {
                timed_out = true;
                break;
            }
            esp_err_t ferr = tinyusb_cdcacm_write_flush(TINYUSB_CDC_ACM_0,
                                                        pdMS_TO_TICKS(20));
            if (ferr != ESP_OK && ferr != ESP_ERR_TIMEOUT) {
                flush_err = ferr;
                break;
            }
            H_DELAY(pdMS_TO_TICKS(1));
            continue;
        }
        offset += queued;
#ifdef HOST_RT_HOOKS
        if (host_cap_obs.partial_done_hook && offset < encoded_len) {
            /* frame half written: hand control back to the fixture; a STOP
             * pressed now must wait for this frame to finish. */
            host_cap_obs.partial_done_hook = 0;
            host_cap_obs.last_tx_writer = host_hook_task_id();
            if (host_cap_obs.partial_done != NULL) {
                void (*cb)(void) = host_cap_obs.partial_done;
                cb();
            }
        }
#endif
#ifdef HOST_RT_HOOKS
        if (offset < encoded_len) {
#if FINDER_SIM_STOP_ENABLED
            /* host model: a priority STOP requested while this ordinary
             * frame is still unfinished (writer holds s_tx_lock) must wait
             * for the frame to complete; record that it was pending then
             * (after the frame completes, the gate releases as normal). */
            if (!priority && !finder_stop_tx_ordinary_allowed(&s_tx_gate)) {
                host_cap_obs.tx_stop_after_partial = 1;
            }
#endif
        }
#endif
    }
#ifdef HOST_RT_HOOKS
#if FINDER_SIM_STOP_ENABLED
    if (!priority && host_cap_obs.tx_stop_after_partial && host_cap_obs.tx_start_in_stop == 0) {
        /* a priority STOP was pending while this ordinary frame was being
         * written (between its chunks) and the frame completed intact: the
         * STOP was deferred until after this frame. */
        host_cap_obs.tx_start_in_stop = 1;
    }
#endif
#endif
    finder_tx_result_t result;
    if (flush_err != ESP_OK) {
        result = finder_tx_classify(offset, encoded_len, false, false);
    } else if (timed_out) {
        result = finder_tx_classify(offset, encoded_len, true, false);
    } else {
        flush_err = tinyusb_cdcacm_write_flush(TINYUSB_CDC_ACM_0, pdMS_TO_TICKS(100));
        result = finder_tx_classify(offset, encoded_len, false, flush_err == ESP_OK);
    }
    if (result == FINDER_TX_ERR_TIMEOUT || result == FINDER_TX_ERR_PARTIAL) {
        s_tx_resync_needed = finder_tx_should_resync(offset, encoded_len, timed_out, false);
        ESP_LOGW(TAG, "send_frame timeout type=%u offset=%u/%u",
                 (unsigned)type, (unsigned)offset, (unsigned)encoded_len);
    } else if (result == FINDER_TX_ERR_FLUSH) {
        s_tx_resync_needed = finder_tx_should_resync(offset, encoded_len, false, true);
        ESP_LOGW(TAG, "send_frame flush failed type=%u err=%d offset=%u/%u",
                 (unsigned)type, (int)flush_err, (unsigned)offset,
                 (unsigned)encoded_len);
    }
    free(raw);
    free(encoded);
#ifdef HOST_RT_HOOKS
    host_tx_frame_hook();
#endif
    tx_release(priority);
#if defined(HOST_RT_HOOKS)
    if (host_cap_obs.step_hook != NULL) host_cap_obs.step_hook(priority ? "tx_prio_done" : "tx_ord_done", result == FINDER_TX_OK ? "ok" : "fail");
#endif
    return result;
}

/* ---- NVS identity ---- */

static void generate_device_id(void)
{
    uint8_t random[16];
    esp_fill_random(random, sizeof(random));
    for (int i = 0; i < 16; i++) {
        snprintf(s_device_id + i * 2, 3, "%02x", random[i]);
    }
    s_device_id[32] = '\0';
}

static void load_identity(void)
{
    nvs_handle_t handle;
    if (nvs_open(NVS_NS, NVS_READWRITE, &handle) != ESP_OK) {
        generate_device_id();
        return;
    }
    size_t length = sizeof(s_device_id);
    if (nvs_get_str(handle, NVS_KEY_DEVICE_ID, s_device_id, &length) != ESP_OK || length < 9) {
        generate_device_id();
        nvs_set_str(handle, NVS_KEY_DEVICE_ID, s_device_id);
    }
    uint8_t secret[32];
    length = sizeof(secret);
    if (nvs_get_blob(handle, NVS_KEY_SECRET, secret, &length) == ESP_OK && length == 32) {
        memcpy(s_secret, secret, 32);
        s_has_secret = true;
    }
    nvs_commit(handle);
    nvs_close(handle);
    ESP_LOGI(TAG, "device %.8s.. paired=%d", s_device_id, (int)s_has_secret);
}

/* Persist the pairing secret.  A pairing is reported ready only after the
 * secret was durably committed; on NVS failure the previous persisted state
 * (unpaired/old secret) stays in effect and the in-memory secret is cleared so
 * the device never appears paired for a pairing the host could lose. */
static bool store_secret(const uint8_t secret[32])
{
    nvs_handle_t handle;
    if (nvs_open(NVS_NS, NVS_READWRITE, &handle) != ESP_OK) {
        memset(s_secret, 0, sizeof(s_secret));
        s_has_secret = false;
        ESP_LOGE(TAG, "nvs pair key open failed");
        return false;
    }
    esp_err_t err = nvs_set_blob(handle, NVS_KEY_SECRET, secret, 32);
    if (err == ESP_OK) {
        err = nvs_commit(handle);
    }
    nvs_close(handle);
    if (err != ESP_OK) {
        memset(s_secret, 0, sizeof(s_secret));
        s_has_secret = false;
        ESP_LOGE(TAG, "nvs pair key commit failed err=%d", (int)err);
        return false;
    }
    memcpy(s_secret, secret, 32);
    s_has_secret = true;
    return true;
}

/* Erase the persisted secret.  On NVS failure the session is still cleared
 * (fail-closed: no further authenticated requests are accepted), but the
 * caller can tell that the durable record may remain for the next boot. */
static bool clear_secret(void)
{
    bool ok = true;
    nvs_handle_t handle;
    if (nvs_open(NVS_NS, NVS_READWRITE, &handle) != ESP_OK) {
        ok = false;
        ESP_LOGE(TAG, "nvs revoke open failed");
    } else {
        esp_err_t err = nvs_erase_key(handle, NVS_KEY_SECRET);
        if (err != ESP_OK && err != ESP_ERR_NVS_NOT_FOUND) {
            ok = false;
        }
        if (ok) {
            err = nvs_commit(handle);
            if (err != ESP_OK) {
                ok = false;
            }
        }
        nvs_close(handle);
        if (!ok) {
            ESP_LOGE(TAG, "nvs revoke commit failed");
        }
    }
    memset(s_secret, 0, sizeof(s_secret));
    s_has_secret = false;
    return ok;
}

/* ---- state ---- */

static void set_state(link_state_t state)
{
    H_TAKE(s_state_lock, portMAX_DELAY);
    bool changed = (s_state != state);
    s_state = state;
    H_GIVE(s_state_lock);
    if (changed && s_state_cb != NULL) {
        s_state_cb();
    }
}

void usb_link_set_state_cb(link_state_cb_t cb) { s_state_cb = cb; }
void usb_link_set_bin_cb(link_bin_cb_t cb) { s_bin_cb = cb; }

link_state_t usb_link_state(void)
{
    H_TAKE(s_state_lock, portMAX_DELAY);
    link_state_t state = s_state;
    H_GIVE(s_state_lock);
    return state;
}

const char *usb_link_pair_code(void) { return s_pair_code; }
bool usb_link_has_secret(void) { return s_has_secret; }
int64_t usb_link_last_rx_ms(void) { return s_last_rx_ms; }
int64_t usb_link_last_ok_rx_ms(void) { return s_last_ok_rx_ms; }
int64_t usb_link_last_auth_error_ms(void) { return s_last_auth_error_ms; }

static void send_hello(void)
{
    char body[160];
    snprintf(body, sizeof(body),
             "{\"device_id\":\"%s\",\"fw\":\"%s\"}", s_device_id, FINDER_FIRMWARE_ID);
    uint16_t seq = alloc_seq();
    if (seq == 0) {
        return;
    }
    /* Phase 15R4A-1: once an ordinary request is pending its seq is reserved
     * (the HELLO reply filter keys on seq), so the sequence counter must not
     * hand that number to a HELLO.  Record the seq under s_pending_lock only
     * when it does not collide with the pending ordinary request. */
    H_TAKE(s_pending_lock, portMAX_DELAY);
    bool hello_seq_ok = !(s_pending_active && seq == s_pending_seq);
    if (hello_seq_ok) {
        s_pending_hello_seq = seq;
    }
    H_GIVE(s_pending_lock);
    if (!hello_seq_ok) {
        return;
    }
    (void)send_frame(LINK_TYPE_HELLO, seq, 0, (const uint8_t *)body, strlen(body), false, false);
    FINDER_LOGD(TAG, "HELLO sent seq=%u", (unsigned)seq);
}

static void handle_hello_reply(const char *json)
{
    cJSON *root = cJSON_Parse(json);
    if (root == NULL) {
        return;
    }
    const cJSON *paired = cJSON_GetObjectItem(root, "paired");
    if (cJSON_IsTrue(paired)) {
        set_state(LINK_STATE_PAIRED);
        s_pair_code[0] = '\0';
#if FINDER_SIM_STOP_ENABLED
        /* HELLO is discovery/pairing only: the session id is a binding
         * input, never an availability grant (Phase 15R2). */
        const cJSON *session = cJSON_GetObjectItem(root, "session_id");
        if (cJSON_IsString(session) && session->valuestring != NULL) {
            if (sim_cap_hello_session(session->valuestring)) {
                usb_link_stop_note_link_down("session_changed");
            }
        } else {
            usb_link_stop_note_link_down("session_missing");
        }
#endif
    } else {
        const cJSON *code = cJSON_GetObjectItem(root, "code");
        if (cJSON_IsString(code)) {
            strncpy(s_pair_code, code->valuestring, sizeof(s_pair_code) - 1);
            s_pair_code[sizeof(s_pair_code) - 1] = '\0';
            set_state(LINK_STATE_UNPAIRED);
        }
#if FINDER_SIM_STOP_ENABLED
        usb_link_stop_note_link_down("unpaired");
#endif
    }
    cJSON_Delete(root);
}

static bool hex_to_bytes(const char *hex, uint8_t *out, size_t bytes)
{
    if (strlen(hex) != bytes * 2) {
        return false;
    }
    for (size_t i = 0; i < bytes; i++) {
        unsigned value = 0;
        if (sscanf(hex + i * 2, "%2x", &value) != 1) {
            return false;
        }
        out[i] = (uint8_t)value;
    }
    return true;
}

static void handle_event(const char *json)
{
    cJSON *root = cJSON_Parse(json);
    if (root == NULL) {
        return;
    }
    const cJSON *event = cJSON_GetObjectItem(root, "event");
    if (cJSON_IsString(event) && strcmp(event->valuestring, "paired") == 0) {
        const cJSON *secret = cJSON_GetObjectItem(root, "secret");
        uint8_t secret_bytes[32];
        if (cJSON_IsString(secret) && hex_to_bytes(secret->valuestring, secret_bytes, 32)) {
            if (store_secret(secret_bytes)) {
                s_pair_code[0] = '\0';
                set_state(LINK_STATE_PAIRED);
#ifdef HOST_RT_HOOKS
                { extern void host_chain_add_ev(int kind, int a, int b); if (host_cap_obs.step_hook != NULL) host_chain_add_ev(0, 11, 0); }
#endif
                ESP_LOGI(TAG, "paired by TouchUI");
            } else {
                // Persistence failed: stay unpaired and ask the host to
                // re-issue/retry pairing; never report a lost pairing ready.
                s_pair_code[0] = '\0';
                set_state(LINK_STATE_UNPAIRED);
                send_hello();
            }
            memset(secret_bytes, 0, sizeof(secret_bytes));
        }
    } else if (cJSON_IsString(event) && strcmp(event->valuestring, "revoked") == 0) {
        bool persisted = clear_secret();
        s_pair_code[0] = '\0';
        set_state(LINK_STATE_REVOKED);
#if FINDER_SIM_STOP_ENABLED
        usb_link_stop_note_link_down("revoked");
#endif
        ESP_LOGI(TAG, "revoked by TouchUI persisted=%d", (int)persisted);
        send_hello();
    }
    cJSON_Delete(root);
}


/* ---- Phase 15B: SIM-only Finder STOP path -------------------------------- */

#if FINDER_SIM_STOP_ENABLED

static int64_t stop_now_ms(void)
{
    return esp_timer_get_time() / 1000;
}

static void stop_publish_locked(void)
{
    s_stop_active_flag = finder_stop_is_active(&s_stop_ctx);
}

/* Phase 15R2 capability binding (SIM builds only).
 *
 * Negotiation runs ONLY on the usb_link task, in the background, on the
 * ordinary (signed) request path — never from a touch/UI path and never as
 * a dependency of a STOP press:
 *   1. The signed HELLO reply (paired) records the relay session id.  It is
 *      a binding input only and never grants capability.
 *   2. Once the session id is known, the link task sends one signed
 *      host.diagnostics request carrying a per-connection challenge:
 *      {version, seq, link_generation, device_id, session_id, epoch (= board
 *      monotonic ms), nonce (16 random bytes hex), frame_key (host-made)}.
 *   3. The signed RESP for exactly that request (seq + link generation) must
 *      echo the challenge and carry finder_sim = {version, stop, sync,
 *      device_id, session_id, transport_epoch, request_key, mac}, where mac
 *      is the host's HMAC-SHA256 (first 16 bytes, hex) over the canonical
 *      binding string below.  Only a relay holding the pairing secret and
 *      an explicitly bound simulation channel can produce it.  STOP and
 *      Sync are separate flags; Sync additionally requires stop == true.
 *   4. Disconnect, revoke, auth failure, device/session/epoch change or a
 *      lost declaration clears the capability at once, bumps the link
 *      generation and voids in-flight STOP/Sync work.  An old or foreign
 *      reply can never restore a new session.
 * The firmware never sends sim=true to authorize itself; the default build
 * has none of this code. */
#define FINDER_SIM_CAP_VERSION 1

static uint32_t cap_crc32(const char *text)
{
    uint32_t crc = 0xFFFFFFFFu;
    const unsigned char *p = (const unsigned char *)text;
    while (*p != '\0') {
        crc ^= *p++;
        for (int bit = 0; bit < 8; bit++) {
            crc = (crc >> 1) ^ (0xEDB88320u & (uint32_t)-(int32_t)(crc & 1u));
        }
    }
    return ~crc;
}

/* Canonical binding string shared with bridge/finder_stop.py. */
static void sim_cap_mac_input(char *out, size_t cap, const char *device,
                              const char *session, const char *transition,
                              uint32_t epoch, const char *nonce,
                              const char *key, bool stop, bool sync)
{
    snprintf(out, cap, "finder_sim|%d|%s|%s|%s|%lu|%s|%s|%s|%s",
             FINDER_SIM_CAP_VERSION, device, session, transition,
             (unsigned long)epoch, nonce, key,
             stop ? "true" : "false", sync ? "true" : "false");
}

static bool sim_cap_mac(const char *input, char out[FINDER_STOP_ID_LEN + 1])
{
    static const char hex[] = "0123456789abcdef";
    uint8_t tag[TAG_LEN];
    memset(tag, 0, sizeof(tag));
    out[0] = '\0';
    if (hmac_tag((const uint8_t *)input, strlen(input), tag) != 0) {
        return false;
    }
    for (int i = 0; i < 16; i++) {
        out[i * 2] = hex[(tag[i] >> 4) & 0x0F];
        out[i * 2 + 1] = hex[tag[i] & 0x0F];
    }
    out[FINDER_STOP_ID_LEN] = '\0';
    memset(tag, 0, sizeof(tag));
    return true;
}

static void cap_retire_seq_locked(uint16_t seq);
static void sim_cap_clear_locked(void)
{
    s_cap_stop = false;
    s_cap_sync = false;
    s_cap_epoch = 0;
    s_cap_declared_epoch = 0;
    s_cap_link_generation = 0;
    if (s_cap_diag_seq != 0) {
        cap_retire_seq_locked(s_cap_diag_seq);
    }
    s_cap_diag_seq = 0;
    s_cap_state = FINDER_SIM_CAP_STATE_IDLE;
    s_cap_deadline_ms = 0;
    s_cap_try_link_generation = 0;
    s_cap_frame_key[0] = '\0';
    s_cap_bound_key[0] = '\0';
    s_cap_nonce[0] = '\0';
    s_cap_last_crc = 0;
    s_cap_fail_streak = 0;
    s_cap_backoff_step = 0;
    s_cap_next_attempt_ms = 0;
    s_sync_req_active = false;
    s_sync_req_seq = 0;
    s_sync_req_link_generation = 0;
    s_stop_frame_key[0] = '\0';
    /* Phase 15R3: a previous verified "Slew stopped" must never outlive the
     * link as a current-state claim; the next connection first shows
     * Unconfirmed (link lost) and no old terminal state overwrites a new
     * session. */
    if (s_stop_ctx.state == FINDER_STOP_STOPPED) {
        s_stop_ctx.state = FINDER_STOP_UNCONFIRMED;
        s_stop_ctx.has_final = false;
        s_stop_ctx.final_state = FINDER_STOP_IDLE;
        snprintf(s_stop_ctx.reason, sizeof(s_stop_ctx.reason), "%s",
                 "link_lost");
    }
}

/* True only while the capability is complete and bound to this connection. */
static bool sim_cap_bound_locked(void)
{
    return s_has_secret && s_state == LINK_STATE_PAIRED &&
           s_cap_stop && s_cap_link_generation != 0 &&
           s_cap_link_generation == s_link_generation &&
           s_cap_session_id[0] != '\0' && s_cap_epoch != 0 &&
           strcmp(s_cap_session_id, s_device_id) != 0;
}

/* Clear capability + bindings, bump the link generation and void in-flight
 * STOP/Sync work.  reason is a short non-secret tag. */
static void sim_cap_clear(const char *reason)
{
    if (s_stop_lock == NULL) {
        return;
    }
    bool notify = false;
    H_TAKE(s_stop_lock, portMAX_DELAY);
    sim_cap_clear_locked();
    s_link_generation++;
    if (s_link_generation == 0) {
        s_link_generation = 1;
    }
    if (finder_stop_link_lost(&s_stop_ctx, stop_now_ms(), reason)) {
        notify = true;
    }
    stop_publish_locked();
    uint32_t obs_gen = s_link_generation;
    H_GIVE(s_stop_lock);
    /* 15R4A-5 SIM-only: events carry the link generation; no formatting,
     * no blocking (atomic store in the obs module). */
    finder_obs_set_link_generation(obs_gen);
    if (notify && s_stop_done_sem != NULL) {
        H_GIVE(s_stop_done_sem);
    }
}

static void usb_link_stop_note_link_down(const char *reason)
{
    sim_cap_clear(reason);
}

/* Session id from the signed HELLO reply while the device is paired: a
 * binding input only, never an availability grant.  A processed HELLO reply
 * is the relay's bootstrap/reconnect indication, so every bound capability
 * is invalidated at once (Phase 15R4A-2): with the same session id the old
 * binding inputs look identical, yet a reconnect must not keep STOP/Sync.
 * A changed id is recorded for the next bind; a fresh signed diagnostics
 * reply over the new connection is required to rebind.  Returns true when
 * the capability was cleared.  Caller must not hold s_stop_lock. */
static bool sim_cap_bound_locked(void);
static bool sim_cap_hello_session(const char *session_id)
{
    if (s_stop_lock == NULL) {
        return false;
    }
    if (!finder_stop_valid_token(session_id, FINDER_STOP_SESSION_MAX) ||
        strcmp(session_id, s_device_id) == 0) {
        sim_cap_clear("session_invalid");
        return true;
    }
    bool cleared = false;
    bool notify = false;
#ifdef HOST_RT_HOOKS
    uint32_t obs_gen = 0;
#endif
    xSemaphoreTake(s_stop_lock, portMAX_DELAY);
    if (s_cap_session_id[0] == '\0' || strcmp(s_cap_session_id, session_id) != 0) {
        snprintf(s_cap_session_id, sizeof(s_cap_session_id), "%s", session_id);
        cleared = true;
    } else if (sim_cap_bound_locked() || s_cap_link_generation != 0) {
        /* same session id, but a capability is bound to this connection (or
         * a try is in flight): the reconnect indication voids it; the next
         * bind needs a fresh signed reply */
        cleared = true;
    }
    if (cleared) {
        sim_cap_clear_locked();
        s_link_generation++;
        if (s_link_generation == 0) {
            s_link_generation = 1;
        }
        if (finder_stop_link_lost(&s_stop_ctx, stop_now_ms(),
                                  "session_changed")) {
            notify = true;
        }
        stop_publish_locked();
#ifdef HOST_RT_HOOKS
        obs_gen = s_link_generation;
#endif
    }
    xSemaphoreGive(s_stop_lock);
#ifdef HOST_RT_HOOKS
    if (cleared) {
        finder_obs_set_link_generation(obs_gen);
    }
#endif
    if (notify && s_stop_done_sem != NULL) {
        xSemaphoreGive(s_stop_done_sem);
    }
    return cleared;
}

bool usb_link_stop_available(void)
{
    if (s_stop_lock == NULL) {
        return false;
    }
    if (xSemaphoreTake(s_stop_lock, pdMS_TO_TICKS(5)) != pdTRUE) {
        return false;
    }
    bool ok = sim_cap_bound_locked();
    H_GIVE(s_stop_lock);
    return ok;
}

bool usb_link_sync_available(void)
{
    if (s_stop_lock == NULL) {
        return false;
    }
    if (xSemaphoreTake(s_stop_lock, pdMS_TO_TICKS(5)) != pdTRUE) {
        return false;
    }
    /* Sync needs its own declaration plus a complete bound STOP channel;
     * a STOP-only channel (sync=false) never enables Sync. */
    bool ok = sim_cap_bound_locked() && s_cap_sync;
    H_GIVE(s_stop_lock);
    return ok;
}

bool usb_link_sim_capability(usb_link_sim_capability_t *out)
{
    if (out == NULL) {
        return false;
    }
    memset(out, 0, sizeof(*out));
    if (s_stop_lock == NULL ||
        H_TAKE(s_stop_lock, pdMS_TO_TICKS(5)) != pdTRUE) {
        return false;
    }
    bool bound = sim_cap_bound_locked();
    out->stop = bound;
    out->sync = bound && s_cap_sync;
    out->link_generation = s_link_generation;
    H_GIVE(s_stop_lock);
    return out->stop || out->sync;
}

uint32_t usb_link_link_generation(void)
{
    if (s_stop_lock == NULL ||
        H_TAKE(s_stop_lock, pdMS_TO_TICKS(5)) != pdTRUE) {
        return 0;
    }
    uint32_t g = s_link_generation;
    H_GIVE(s_stop_lock);
    return g;
}

#ifdef HOST_RT_HOOKS
/* Host-only observation globals (15R4A-0/1 shims; never product logic). */
static unsigned char *host_cap_guard_ptr = NULL;
int host_cap_tx_lock_free_peek(void)
{
    /* host-only: the TX bus mutex is free (count 1, no waiter) */
    if (s_tx_lock == NULL) return 0;
    return xSemaphoreTake(s_tx_lock, 0) == pdTRUE ? (xSemaphoreGive(s_tx_lock), 1) : 0;
}
SemaphoreHandle_t host_tx_lock_handle(void) { return s_tx_lock; }
SemaphoreHandle_t host_stop_done_sem_get(void) { return s_stop_done_sem; }
SemaphoreHandle_t host_stop_sem_get_chain(void) { return s_stop_sem; }
SemaphoreHandle_t host_stop_lock_get_chain(void) { return s_stop_lock; }
/* host-only 15R4A-3: run the product deadline settle (inside the product
 * usb_link_stop_status() -> usb_link_stop_settle_locked) with no caller
 * lock held and no task running; logs the observed state/generation. */
void host_tx_settle_observe(int gen)
{
    usb_link_stop_status_t st;
    usb_link_stop_status(&st);
    host_chain_add_ev(0, 10, (gen & 0xFFFF) | ((int)st.generation << 16));
    host_chain_add_ev(0, 12, (int)st.state);
}

static size_t s_host_frame_size = 0;
int host_frame_size_snapshot(void) { return (int)s_host_frame_size; }
#endif
/* Phase 15R4A-2: bounded in-flight capability challenge record engine.
 *
 * Invariants (see internal/esp32-finder/45_PHASE15R4A_PROGRESS.md):
 *  - ONE seq per challenge: challenge "seq" == REQ frame header == in-flight
 *    record == RESP frame header == signed echo.  It is allocated once from
 *    the shared allocator (alloc_seq_ex(true)) and is reserved there until
 *    it is retired, so no HELLO / STOP / ordinary request can alias it.
 *  - The link task (RX) never waits for a reply: it only advances the state
 *    under s_stop_lock (short critical sections, no I/O under the lock) and
 *    receive matching is a seq/generation check.  The single TX is performed
 *    by the STOP worker when it is idle, or by the semaphore-gated
 *    challenge TX service for a waiting thread inside the STOP worker.
 *  - Every try is registered (seq, link generation, session, nonce, frame
 *    key, declared epoch, monotonic deadline) before the TX is allowed; the
 *    reply is accepted only for the same link generation (a cleared, lost or
 *    replaced connection invalidates it at once), a valid HMAC and a
 *    matching echo.  At most one challenge is in flight.
 *  - States: IDLE (unbound) -> QUEUED (registered) -> WAIT (TX done,
 *    deadline armed) -> BOUND (validated capability) or BACKOFF (failure:
 *    loss, send failure, no capability, invalid reply).  BACKOFF retries a
 *    read-only challenge after an explicit delay; STOP/Sync are never
 *    replayed automatically. */
static bool cap_seq_is_retired_locked(uint16_t seq)
{
    return seq != 0 && (seq == s_cap_retired[0] || seq == s_cap_retired[1] ||
                        seq == s_cap_retired[2] || seq == s_cap_retired[3]);
}

static void cap_retire_seq_locked(uint16_t seq)
{
    if (seq == 0) {
        return;
    }
    s_cap_retired[3] = s_cap_retired[2];
    s_cap_retired[2] = s_cap_retired[1];
    s_cap_retired[1] = s_cap_retired[0];
    s_cap_retired[0] = seq;
    s_seq_wrap_skip++;
}

static void cap_backoff_schedule_locked(void)
{
    size_t count = sizeof(FINDER_SIM_CAP_BACKOFF_MS) /
                   sizeof(FINDER_SIM_CAP_BACKOFF_MS[0]);
    if (s_cap_backoff_step < count) {
        s_cap_backoff_step++;
    }
    size_t idx = (s_cap_backoff_step == 0) ? 0 : (size_t)(s_cap_backoff_step - 1);
    if (idx >= count) {
        idx = count - 1;
    }
    s_cap_fail_streak = (int)s_cap_backoff_step;
    s_cap_next_attempt_ms = stop_now_ms() + FINDER_SIM_CAP_BACKOFF_MS[idx];
}

/* Finish the in-flight challenge (if it is still `seq`) and schedule the
 * backoff.  No-op when `seq` is no longer the in-flight challenge. */
static void cap_finish_backoff_locked(uint16_t seq)
{
    if (seq == 0 || s_cap_diag_seq != seq) {
        return;
    }
    cap_retire_seq_locked(seq);
    s_cap_diag_seq = 0;
    s_cap_frame_key[0] = '\0';
    s_cap_nonce[0] = '\0';
    s_cap_deadline_ms = 0;
    s_cap_try_link_generation = 0;
    s_cap_state = FINDER_SIM_CAP_STATE_BACKOFF;
    cap_backoff_schedule_locked();
}

static void cap_finish_bound_locked(uint16_t seq)
{
    if (seq != 0) {
        cap_retire_seq_locked(seq);
    }
    s_cap_diag_seq = 0;
    s_cap_frame_key[0] = '\0';
    s_cap_nonce[0] = '\0';
    s_cap_deadline_ms = 0;
    s_cap_try_link_generation = 0;
    s_cap_next_attempt_ms = 0;
    s_cap_backoff_step = 0;
    s_cap_fail_streak = 0;
    s_cap_state = FINDER_SIM_CAP_STATE_BOUND;
}

/* 15R4B-3: the reply deadline (TX done + FINDER_SIM_CAP_REPLY_TIMEOUT_MS) is
 * checked by the product code itself, not only by usb_link_sim_cap_tick():
 * a reply that is parsed or that waits for s_stop_lock while the deadline
 * passes must never bind the capability.  The tick only commits a late
 * timeout on its own; a try at or past its deadline is never granted again.
 * s_stop_lock held. */
static bool cap_try_expired_locked(void)
{
    return s_cap_state == FINDER_SIM_CAP_STATE_WAIT &&
           s_cap_deadline_ms != 0 && stop_now_ms() >= s_cap_deadline_ms;
}

/* Non-blocking state advance called from the link task each loop (no I/O,
 * only a short s_stop_lock section).  Handles the reply deadline (loss ->
 * backoff, never a permanently outstanding challenge). */
static void usb_link_sim_cap_tick(void)
{
    if (s_stop_lock == NULL) {
        return;
    }
    if (xSemaphoreTake(s_stop_lock, 0) != pdTRUE) {
        return;
    }
    if (s_cap_diag_seq != 0 &&
        (s_cap_state == FINDER_SIM_CAP_STATE_QUEUED ||
         s_cap_state == FINDER_SIM_CAP_STATE_WAIT)) {
        if (s_cap_state == FINDER_SIM_CAP_STATE_WAIT &&
            s_cap_deadline_ms != 0 && stop_now_ms() >= s_cap_deadline_ms) {
            cap_finish_backoff_locked(s_cap_diag_seq);
        } else if (s_cap_state == FINDER_SIM_CAP_STATE_QUEUED &&
                   s_cap_try_link_generation != s_link_generation) {
            cap_finish_backoff_locked(s_cap_diag_seq);
        }
    }
    xSemaphoreGive(s_stop_lock);
}

/* Signed RESP for capability negotiation (called from handle_payload on the
 * link task).  Returns true when the frame belonged to the in-flight
 * challenge (it is consumed there and must not advance the ordinary request
 * slot).  Never called on unauthenticated frames. */
static bool usb_link_sim_cap_on_resp(uint8_t type, uint16_t seq,
                                     bool authenticated, const char *text)
{
#ifdef HOST_RT_HOOKS
    host_cap_obs.on_resp_calls++;
    if (!authenticated) host_cap_obs.on_resp_noauth++;
#endif
    if (s_stop_lock == NULL || type != LINK_TYPE_RESP || text == NULL ||
        !authenticated) {
        return false;
    }
    /* Phase 15R4A-1/2: only the reply matching the outstanding challenge is
     * ours; an ordinary reply can never carry the challenge seq. */
    if (xSemaphoreTake(s_stop_lock, pdMS_TO_TICKS(5)) != pdTRUE) {
        return false;
    }
    bool cap_seq_match = s_cap_diag_seq != 0 && seq == s_cap_diag_seq &&
                         (s_cap_state == FINDER_SIM_CAP_STATE_QUEUED ||
                          s_cap_state == FINDER_SIM_CAP_STATE_WAIT);
    uint16_t expect = s_cap_diag_seq;
    uint32_t gen = s_link_generation;
    uint32_t try_gen = s_cap_try_link_generation;
    xSemaphoreGive(s_stop_lock);
    if (!cap_seq_match) {
        return false;
    }
    if (strstr(text, "\"finder_sim\"") == NULL) {
        /* Phase 15R4A-2: the reply to OUR challenge carries no capability
         * field at all: the negotiation failed (never grants); the entry is
         * finished and the backoff retries a read-only challenge. */
        cJSON *root = cJSON_Parse(text);
        bool ok200 = root != NULL && cJSON_IsObject(root);
        if (ok200) {
            const cJSON *status = cJSON_GetObjectItem(root, "status");
            ok200 = cJSON_IsNumber(status) && status->valueint == 200;
        }
        if (root != NULL) {
            cJSON_Delete(root);
        }
        if (xSemaphoreTake(s_stop_lock, pdMS_TO_TICKS(5)) != pdTRUE) {
            /* Lock busy at/after the deadline: the try is already dead
             * (cap_try_expired_locked rejects any later reply). */
            return true;
        }
        if (s_cap_diag_seq == seq && s_cap_state != FINDER_SIM_CAP_STATE_BOUND) {
            bool late = cap_try_expired_locked();
            cap_finish_backoff_locked(seq);
            if (late) {
                /* the reply arrived at/after the deadline: judged as the
                 * timeout (same accounting as a timeout commit) */
#ifdef HOST_RT_HOOKS
                host_cap_obs.late_reply_rejected++;
#endif
                stop_publish_locked();
            }
        }
        xSemaphoreGive(s_stop_lock);
        return true;
    }
    cJSON *root = cJSON_Parse(text);
    if (root == NULL) {
        return false;
    }
    bool consumed = false;
    bool notify = false;
    if (xSemaphoreTake(s_stop_lock, pdMS_TO_TICKS(5)) != pdTRUE) {
        cJSON_Delete(root);
        return false;
    }
    /* Phase 15R2: the reply is consumed only when its frame seq is the
     * outstanding request seq, the signed echo carries that exact seq and
     * link generation, and the MAC (keyed by the pairing secret) covers the
     * device, session, declared epoch, nonce and request key. */
    if (seq != expect || expect == 0 || s_cap_frame_key[0] == '\0' ||
        s_cap_state == FINDER_SIM_CAP_STATE_BOUND) {
        cJSON_Delete(root);
        xSemaphoreGive(s_stop_lock);
        return false;
    }
    if (cap_try_expired_locked()) {
        /* Parsed (or waiting for the lock) across the deadline: the try is
         * over, nothing is granted, whatever the reply carries. */
#ifdef HOST_RT_HOOKS
        host_cap_obs.late_reply_rejected++;
        host_cap_obs.late_commit_by_resp++;
        host_fx_note_backoff(seq);
#endif
        cap_finish_backoff_locked(seq);
        stop_publish_locked();
        cJSON_Delete(root);
        xSemaphoreGive(s_stop_lock);
        return true;
    }
    if (try_gen != gen || s_cap_try_link_generation != try_gen) {
        /* Connection changed (lost / session changed / revoked) since the
         * challenge was registered: a stale reply never binds anything. */
        cap_finish_backoff_locked(seq);
        cJSON_Delete(root);
        xSemaphoreGive(s_stop_lock);
        return true;
    }
    {
        uint32_t crc = cap_crc32(text);
        consumed = true;
        if (s_cap_last_crc == crc) {
            /* Byte-identical repeat of the handled reply: nothing new. */
        } else {
            s_cap_last_crc = crc;
            const cJSON *status = cJSON_GetObjectItem(root, "status");
            const cJSON *body = cJSON_GetObjectItem(root, "body");
            const cJSON *okf = cJSON_IsObject(body)
                                   ? cJSON_GetObjectItem(body, "ok") : NULL;
            const cJSON *result = cJSON_IsObject(body)
                                      ? cJSON_GetObjectItem(body, "result") : NULL;
            const cJSON *proto = cJSON_IsObject(result)
                                     ? cJSON_GetObjectItem(result, "protocol_version")
                                     : NULL;
            const cJSON *echo = cJSON_IsObject(result)
                                    ? cJSON_GetObjectItem(result, "finder_sim_echo")
                                    : NULL;
            const cJSON *cap = cJSON_IsObject(result)
                                   ? cJSON_GetObjectItem(result, "finder_sim") : NULL;
            bool ok200 = cJSON_IsNumber(status) && status->valueint == 200 &&
                         cJSON_IsTrue(okf) && cJSON_IsObject(result) &&
                         cJSON_IsNumber(proto) && proto->valuedouble >= 1.0;
            /* The consumed frame must be the reply to THIS binding request. */
            bool echo_ok = false;
            if (ok200 && cJSON_IsObject(echo) && cJSON_GetArraySize(echo) == 2) {
                const cJSON *e_seq = cJSON_GetObjectItem(echo, "seq");
                const cJSON *e_gen = cJSON_GetObjectItem(echo, "link_generation");
                echo_ok = cJSON_IsNumber(e_seq) && cJSON_IsNumber(e_gen) &&
                          (double)e_seq->valuedouble == (double)expect &&
                          (double)e_gen->valuedouble == (double)gen;
            }
            if (ok200 && echo_ok && cap == NULL) {
                /* Signed bound reply without a declaration: a failed try. */
                cap_finish_backoff_locked(seq);
            } else if (ok200 && echo_ok && cJSON_IsObject(cap)) {
                const cJSON *v = cJSON_GetObjectItem(cap, "version");
                const cJSON *st = cJSON_GetObjectItem(cap, "stop");
                const cJSON *sy = cJSON_GetObjectItem(cap, "sync");
                const cJSON *dv = cJSON_GetObjectItem(cap, "device_id");
                const cJSON *ss = cJSON_GetObjectItem(cap, "session_id");
                const cJSON *ep = cJSON_GetObjectItem(cap, "transport_epoch");
                const cJSON *rk = cJSON_GetObjectItem(cap, "request_key");
                const cJSON *mc = cJSON_GetObjectItem(cap, "mac");
                /* Strict shape: exact 8 keys, integer version, real JSON
                 * booleans, string fields. */
                bool shape = cJSON_GetArraySize(cap) == 8 &&
                             cJSON_IsNumber(v) &&
                             v->valuedouble == (double)FINDER_SIM_CAP_VERSION &&
                             cJSON_IsBool(st) && cJSON_IsBool(sy) &&
                             cJSON_IsString(dv) && cJSON_IsString(ss) &&
                             cJSON_IsNumber(ep) && ep->valuedouble >= 1.0 &&
                             ep->valuedouble <= 4294967295.0 &&
                             (double)(uint32_t)ep->valuedouble == ep->valuedouble &&
                             cJSON_IsString(rk) && cJSON_IsString(mc);
                bool stop_val = false, sync_val = false;
                bool bound_ok = false;
                if (shape) {
                    stop_val = (st->type == cJSON_True);
                    sync_val = (sy->type == cJSON_True);
                    uint32_t epoch = (uint32_t)ep->valuedouble;
                    char input[400];
                    char expect_mac[FINDER_STOP_ID_LEN + 1];
                    sim_cap_mac_input(input, sizeof(input), dv->valuestring,
                                      ss->valuestring, "accept", epoch,
                                      s_cap_nonce, s_cap_frame_key,
                                      stop_val, sync_val);
                    bound_ok = strcmp(dv->valuestring, s_device_id) == 0 &&
                               strcmp(ss->valuestring, s_cap_session_id) == 0 &&
                               epoch == s_cap_declared_epoch &&
                               strcmp(rk->valuestring, s_cap_frame_key) == 0 &&
                               strlen(mc->valuestring) == FINDER_STOP_ID_LEN &&
                               sim_cap_mac(input, expect_mac) &&
                               strcmp(expect_mac, mc->valuestring) == 0;
                }
#ifdef HOST_RT_HOOKS
                { extern int host_cap_bound_verdict; host_cap_bound_verdict = bound_ok ? 1 : 0; }
#endif
                if (bound_ok) {
                    bool was_stop = s_cap_stop;
                    s_cap_stop = stop_val;
                    s_cap_sync = stop_val && sync_val;
                    s_cap_epoch = (uint32_t)ep->valuedouble;
                    s_cap_link_generation = gen;
                    snprintf(s_cap_bound_key, sizeof(s_cap_bound_key), "%s",
                             rk->valuestring);
                    if (was_stop && !s_cap_stop &&
                        finder_stop_link_lost(&s_stop_ctx, stop_now_ms(),
                                              "capability_lost")) {
                        notify = true;
                    }
                    if (s_sync_req_active &&
                        (!s_cap_stop || !s_cap_sync) &&
                        s_sync_req_link_generation == gen) {
                        s_sync_req_active = false;
                    }
                    if (cap_try_expired_locked()) {
#ifdef HOST_RT_HOOKS
                        host_cap_obs.late_reply_rejected++;
                        host_cap_obs.late_commit_by_resp++;
                        host_fx_note_backoff(seq);
#endif
                        cap_finish_backoff_locked(seq);
                    } else {
                        cap_finish_bound_locked(seq);
                    }
                } else {
                    /* Invalid or foreign declaration: never authorizes and
                     * never erases a capability that is already bound. */
                    cap_finish_backoff_locked(seq);
                }
            } else {
                /* Wrong status, echo mismatch / missing echo, no object cap:
                 * an invalid or foreign reply never binds and finishes the
                 * try (backoff, then a fresh read-only challenge). */
                cap_finish_backoff_locked(seq);
            }
            stop_publish_locked();
        }
    }
    cJSON_Delete(root);
    xSemaphoreGive(s_stop_lock);
    if (notify && s_stop_done_sem != NULL) {
        xSemaphoreGive(s_stop_done_sem);
    }
    return consumed;
}

/* ---- background capability negotiation: queued → TX → wait → bound/backoff
 * The link task calls this each loop while paired: it only registers a new
 * challenge (state IDLE/BACKOFF with the backoff elapsed) under s_stop_lock.
 * The TX itself is done, outside the lock, by whichever thread serves the
 * challenge TX slot (the STOP worker when idle, or the TX service invoked
 * from its wait path).  The reply wait is non-blocking: the deadline is
 * checked by usb_link_sim_cap_tick() in the link task. */
static void usb_link_sim_cap_negotiate(void)
{
    if (s_stop_lock == NULL || !s_has_secret ||
        s_state != LINK_STATE_PAIRED) {
        return;
    }
    if (xSemaphoreTake(s_stop_lock, 0) != pdTRUE) {
        return;
    }
    if (s_cap_session_id[0] == '\0' || s_cap_diag_seq != 0 ||
        s_cap_state == FINDER_SIM_CAP_STATE_BOUND) {
        xSemaphoreGive(s_stop_lock);
        return;
    }
    if (s_cap_state == FINDER_SIM_CAP_STATE_QUEUED ||
        s_cap_state == FINDER_SIM_CAP_STATE_WAIT) {
        xSemaphoreGive(s_stop_lock);
        return;
    }
    int64_t now_ms = stop_now_ms();
    if (s_cap_next_attempt_ms != 0 && now_ms < s_cap_next_attempt_ms) {
        xSemaphoreGive(s_stop_lock);
        return;
    }
    uint16_t seq = alloc_seq_challenge();
    if (seq == 0) {
        xSemaphoreGive(s_stop_lock);
        return;
    }
    uint8_t rnd[16];
    static const char hex[] = "0123456789abcdef";
    char frame_key[FINDER_STOP_ID_BUF];
    char nonce[FINDER_STOP_ID_BUF];
    esp_fill_random(rnd, sizeof(rnd));
    for (int i = 0; i < 16; i++) {
        frame_key[i * 2] = hex[(rnd[i] >> 4) & 0x0F];
        frame_key[i * 2 + 1] = hex[rnd[i] & 0x0F];
    }
    frame_key[32] = '\0';
    esp_fill_random(rnd, sizeof(rnd));
    for (int i = 0; i < 16; i++) {
        nonce[i * 2] = hex[(rnd[i] >> 4) & 0x0F];
        nonce[i * 2 + 1] = hex[rnd[i] & 0x0F];
    }
    nonce[32] = '\0';
    uint32_t declared_epoch = (uint32_t)((uint64_t)now_ms & 0xFFFFFFFFu);
    {
        /* The key sent to the relay binds to this connection (sha256 of
         * the host-made frame key and the declared epoch); the relay echoes
         * it in the signed MAC and requires the same key on every bound
         * STOP/Sync. */
        uint8_t conn_digest[32];
        char conn_input[80];
        char conn_key[33];
        snprintf(conn_input, sizeof(conn_input), "%s|%u", frame_key,
                 (unsigned)declared_epoch);
        mbedtls_sha256((const unsigned char *)conn_input, strlen(conn_input),
                       conn_digest, 0);
        for (int i = 0; i < 16; i++) {
            snprintf(conn_key + i * 2, 3, "%02x", conn_digest[i]);
        }
        memcpy(frame_key, conn_key, 33);
    }
    /* Register the in-flight challenge (seq, generation, session, nonce,
     * frame key, declared epoch) BEFORE any byte can be sent. */
    s_cap_diag_seq = seq;
    s_cap_state = FINDER_SIM_CAP_STATE_QUEUED;
    s_cap_try_link_generation = s_link_generation;
    s_cap_declared_epoch = declared_epoch;
    s_cap_deadline_ms = 0;
    s_cap_last_crc = 0;
    snprintf(s_cap_frame_key, sizeof(s_cap_frame_key), "%s", frame_key);
    snprintf(s_cap_nonce, sizeof(s_cap_nonce), "%s", nonce);
    xSemaphoreGive(s_stop_lock);
    /* Wake the STOP worker so an idle worker sends the queued challenge. */
    if (s_cap_tx_wake_sem != NULL) {
        xSemaphoreGive(s_cap_tx_wake_sem);
    }
}

/* Called by the challenge TX service after the single challenge TX attempt.
 * Registers the wait (TX ok) or finishes with the backoff (TX failure /
 * connection changed while queued). */
static void usb_link_sim_cap_tx_done(uint16_t seq, bool ok)
{
    if (s_stop_lock == NULL || seq == 0) {
        return;
    }
    if (xSemaphoreTake(s_stop_lock, pdMS_TO_TICKS(5)) != pdTRUE) {
        return;
    }
    if (s_cap_diag_seq == seq && s_cap_state == FINDER_SIM_CAP_STATE_QUEUED) {
        if (ok && s_cap_try_link_generation == s_link_generation) {
            s_cap_state = FINDER_SIM_CAP_STATE_WAIT;
            s_cap_deadline_ms = stop_now_ms() + FINDER_SIM_CAP_REPLY_TIMEOUT_MS;
        } else {
            cap_finish_backoff_locked(seq);
        }
    }
    xSemaphoreGive(s_stop_lock);
}

/* Serve the queued challenge TX.  At most one thread owns the TX at a time
 * (s_cap_tx_serial_sem, non-blocking); the per-attempt owner is marked in
 * s_cap_tx_active so send_frame() grants it the normal TX turn right after
 * any frame already being written finishes and after a pending priority STOP
 * frame (never between a half-written COBS frame; STOP keeps its turn).
 * timeout_ms > 0 (STOP worker used as the dedicated TX context): wait up to
 * that long for the single TX slot when another context is writing; 0
 * (link task calling it from its poll loop): never wait. */
static void usb_link_sim_cap_tx_service(uint32_t timeout_ms)
{
    if (s_stop_lock == NULL || s_cap_tx_serial_sem == NULL) {
        return;
    }
    if (timeout_ms == 0 &&
        xSemaphoreTake(s_cap_tx_serial_sem, 0) != pdTRUE) {
        return;
    }
    if (timeout_ms > 0 &&
        xSemaphoreTake(s_cap_tx_serial_sem, pdMS_TO_TICKS(timeout_ms)) != pdTRUE) {
        return;
    }
    uint16_t seq = 0;
    uint32_t gen = 0;
    uint32_t declared_epoch = 0;
    char session[FINDER_STOP_SESSION_BUF];
    char nonce[FINDER_STOP_ID_BUF];
    char frame_key[FINDER_STOP_ID_BUF];
    char device_echo[FINDER_STOP_DEVICE_BUF];
    session[0] = '\0';
    nonce[0] = '\0';
    frame_key[0] = '\0';
    device_echo[0] = '\0';
    if (xSemaphoreTake(s_stop_lock, pdMS_TO_TICKS(5)) == pdTRUE) {
        if (s_cap_diag_seq != 0 &&
            s_cap_state == FINDER_SIM_CAP_STATE_QUEUED && !s_cap_tx_active) {
            seq = s_cap_diag_seq;
            gen = s_cap_try_link_generation;
            declared_epoch = s_cap_declared_epoch;
            snprintf(session, sizeof(session), "%s", s_cap_session_id);
            snprintf(nonce, sizeof(nonce), "%s", s_cap_nonce);
            snprintf(frame_key, sizeof(frame_key), "%s", s_cap_frame_key);
            snprintf(device_echo, sizeof(device_echo), "%s", s_device_id);
            s_cap_tx_active = 1;
        }
        xSemaphoreGive(s_stop_lock);
    }
    if (seq == 0) {
        xSemaphoreGive(s_cap_tx_serial_sem);
        return;
    }
    char request[768];
    int n = snprintf(request, sizeof(request),
        "{\"device_id\":\"%s\",\"method\":\"POST\",\"path\":\"/api/command\","
        "\"body\":{\"command\":\"host.diagnostics\",\"params\":{"
        "\"finder_sim_challenge\":{\"version\":%d,\"seq\":%u,"
        "\"link_generation\":%lu,\"device_id\":\"%s\",\"session_id\":\"%s\","
        "\"transport_epoch\":%lu,\"nonce\":\"%s\",\"request_key\":\"%s\"}}},"
        "\"headers\":{}}",
        device_echo, FINDER_SIM_CAP_VERSION, (unsigned)seq, (unsigned long)gen,
        device_echo, session, (unsigned long)declared_epoch, nonce,
        frame_key);
    bool ok = false;
    if (n > 0 && (size_t)n < sizeof(request)) {
        static char cap_tx_body[1024];
        size_t id_len = strlen(s_device_id);
        size_t body_len = 1 + id_len + (size_t)n;
        if (body_len <= sizeof(cap_tx_body)) {
            cap_tx_body[0] = (uint8_t)id_len;
            memcpy(cap_tx_body + 1, s_device_id, id_len);
            memcpy(cap_tx_body + 1 + id_len, request, (size_t)n);
#if defined(HOST_RT_HOOKS) && FINDER_SIM_STOP_ENABLED
            { extern void host_exec_hook(int cap_tx, const char *kind);
              host_exec_hook(1, "cap");
              if (host_cap_obs.fail_next_cap_tx) {
                  host_cap_obs.fail_next_cap_tx = 0;   /* one fault only */
                  /* host-only TX fault injection (15R4A-2, mirror of the
                   * POSTPROCESS hook): the bounded TX-bus attempt fails and
                   * the challenge attempt returns FINDER_TX_ERR_TIMEOUT */
                  s_cap_tx_active = 0;
                  usb_link_sim_cap_tx_done(seq, false);
                  xSemaphoreGive(s_cap_tx_serial_sem);
                  return;   /* the one bounded attempt failed; nothing sent */
              } }
#endif
            finder_tx_result_t tx = send_frame_ex(LINK_TYPE_REQ, seq, 0,
                                                  (const uint8_t *)cap_tx_body,
                                                  body_len, true, false, true);
            ok = (tx == FINDER_TX_OK);
        }
    }
    s_cap_tx_active = 0;
    usb_link_sim_cap_tx_done(seq, ok);
    xSemaphoreGive(s_cap_tx_serial_sem);
}

bool usb_link_stop_active(void)
{
    return s_stop_active_flag;
}

/* Outcome of the most recent usb_link_stop_press() call on the UI thread
 * (STARTED / ALREADY_ACTIVE / UNAVAILABLE / NOT_READY / IGNORED). */
finder_stop_press_result_t usb_link_stop_last_result(void)
{
    return s_stop_press_last;
}

void usb_link_stop_status(usb_link_stop_status_t *out)
{
    if (out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    out->state = FINDER_STOP_IDLE;
    if (s_stop_lock == NULL) {
        return;
    }
    if (xSemaphoreTake(s_stop_lock, pdMS_TO_TICKS(5)) != pdTRUE) {
        return;
    }
    /* Never report a stale in-flight state past the deadline. */
    usb_link_stop_settle_locked();
    out->state = s_stop_ctx.state;
    out->active = finder_stop_is_active(&s_stop_ctx);
    out->generation = s_stop_ctx.generation;
    H_GIVE(s_stop_lock);
}

/* Phase 15R3: commit the deadline while the state lock is held.  A request
 * still waiting at now >= deadline becomes Unconfirmed here, independent of
 * whether the STOP task (or the background timeout task) is scheduled. */
static void usb_link_stop_settle_locked(void)
{
#if defined(HOST_RT_HOOKS)
    if (host_cap_obs.step_hook != NULL) host_cap_obs.step_hook("settle_enter", "enter");
    if (host_cap_obs.step_hook != NULL) host_cap_obs.step_hook("settle_leave", "leave");
#endif
    if (s_stop_ctx.active && s_stop_ctx.state == FINDER_STOP_REQUESTED &&
        stop_now_ms() >= s_stop_ctx.deadline_ms) {
        if (finder_stop_timeout(&s_stop_ctx, s_stop_ctx.deadline_ms) ||
            s_stop_ctx.state == FINDER_STOP_UNCONFIRMED) {
#if FINDER_SIM_STOP_ENABLED
            /* obs only (atomic, no formatting): the commit is at the
             * absolute deadline; recorded with the deadline time. */
            finder_obs_note_stop_final(FINDER_STOP_UNCONFIRMED, "timeout",
                                       s_stop_ctx.deadline_ms);
#endif
            if (s_stop_done_sem != NULL) {
                H_GIVE(s_stop_done_sem);
            }
        }
        stop_publish_locked();
    }
}

/* Called by the UI only after it has actually rendered the current state
 * (generation = the one the refresh observed).  Promotes ACCEPTED -> final
 * only for that exact generation; a stale or cross-generation observation,
 * or a new press that already replaced the request, changes nothing. */
void usb_link_stop_ui_observed(uint32_t generation)
{
    if (s_stop_lock == NULL) {
        return;
    }
    if (xSemaphoreTake(s_stop_lock, pdMS_TO_TICKS(5)) != pdTRUE) {
        return;
    }
    if (generation != 0 && generation == s_stop_ctx.generation &&
        finder_stop_promote(&s_stop_ctx)) {
        stop_publish_locked();
    }
    H_GIVE(s_stop_lock);
}

bool usb_link_stop_press(void)
{
    if (s_stop_lock == NULL || s_stop_sem == NULL) {
        return false;
    }
    if (!s_has_secret || usb_link_state() != LINK_STATE_PAIRED) {
        usb_link_stop_note_link_down("not_paired");
        s_stop_press_last = FINDER_STOP_PRESS_UNAVAILABLE;
#if FINDER_SIM_STOP_ENABLED
        finder_obs_event(FINDER_OBS_SRC_CONFIG, "", "cap", stop_now_ms(),
                         "unbound", "not_paired");
        finder_obs_note_stop_press((int)FINDER_STOP_PRESS_UNAVAILABLE, 0,
                                   stop_now_ms());
#endif
        return false;
    }
    s_stop_press_last = FINDER_STOP_PRESS_IGNORED;
    if (xSemaphoreTake(s_stop_lock, pdMS_TO_TICKS(5)) != pdTRUE) {
#if FINDER_SIM_STOP_ENABLED
        finder_obs_note_stop_press((int)FINDER_STOP_PRESS_NOT_READY, 0,
                                   stop_now_ms());
        finder_obs_event(FINDER_OBS_SRC_STOP_TRIGGER, "stop", "press",
                         stop_now_ms(), "not_ready", "lock_busy");
#endif
        return false;
    }
    /* Phase 15R3: apply the deadline before admitting or merging a press, so
     * an expired request (timeout task not scheduled yet) never blocks the
     * operator's next explicit press. */
    usb_link_stop_settle_locked();
    if (finder_stop_is_active(&s_stop_ctx)) {
        /* Duplicate contact while one STOP is in flight is merged. */
        s_stop_press_last = FINDER_STOP_PRESS_ALREADY_ACTIVE;
        H_GIVE(s_stop_lock);
#if FINDER_SIM_STOP_ENABLED
        finder_obs_note_stop_press((int)FINDER_STOP_PRESS_ALREADY_ACTIVE,
                                   s_stop_ctx.generation, stop_now_ms());
#endif
        return true;
    }
    if (!sim_cap_bound_locked()) {
        /* No bound, authenticated simulation capability: zero writes. */
        s_stop_press_last = FINDER_STOP_PRESS_UNAVAILABLE;
        H_GIVE(s_stop_lock);
#if FINDER_SIM_STOP_ENABLED
        finder_obs_event(FINDER_OBS_SRC_CONFIG, "", "cap", stop_now_ms(),
                         "unbound", "no_bound_capability");
        finder_obs_note_stop_press((int)FINDER_STOP_PRESS_UNAVAILABLE, 0,
                                   stop_now_ms());
#endif
        return false;
    }
    uint16_t seq = alloc_seq();
    uint8_t random_bytes[16];
    char stop_id[FINDER_STOP_ID_BUF];
    esp_fill_random(random_bytes, sizeof(random_bytes));
    finder_stop_format_id(stop_id, random_bytes);
    bool started = seq != 0 &&
        finder_stop_begin(&s_stop_ctx, stop_id, s_device_id,
                          s_cap_session_id, s_link_generation, seq,
                          stop_now_ms(), FINDER_STOP_TIMEOUT_MS);
#if FINDER_SIM_STOP_ENABLED
    if (started) {
        /* 15R4A-5 SIM-only: each accepted press opens a new operation round
         * with a short alias valid for this round only ("stop<N>") and the
         * new STOP generation.  Only in-memory counters; no output here. */
        static uint32_t s_obs_press_round = 0;
        char obs_alias[FINDER_OBS_ALIAS_MAX];
        s_obs_press_round++;
        unsigned v = s_obs_press_round;
        char digits[8];
        int nd = 0;
        do {
            digits[nd++] = (char)('0' + (int)(v % 10u));
            v /= 10u;
        } while (v != 0 && nd < 7);
        obs_alias[0] = 's'; obs_alias[1] = 't'; obs_alias[2] = 'o';
        obs_alias[3] = 'p';
        for (int k = 0; k < nd; k++) {
            obs_alias[4 + k] = digits[nd - 1 - k];
        }
        obs_alias[4 + nd] = '\0';
        finder_obs_op_begin(obs_alias, s_stop_ctx.generation);
    }
#endif
    if (started) {
        snprintf(s_stop_frame_key, sizeof(s_stop_frame_key), "%s",
                 s_cap_bound_key);
    }
    stop_publish_locked();
    H_GIVE(s_stop_lock);
    if (started) {
        /* Registered in the single STOP slot; the STOP task sends it. */
        s_stop_press_last = FINDER_STOP_PRESS_STARTED;
#ifdef HOST_RT_HOOKS
        { extern int host_gate_gate_waiting; extern long host_stop_enter_started;
          extern long host_stop_enter_with_wait;
          host_stop_enter_started++;
          if (host_gate_gate_waiting) host_stop_enter_with_wait++; }
        { extern void host_stop_note_params(const char *id, const char *dev, uint32_t gen, uint16_t seq, const char *key);
          host_stop_note_params(stop_id, s_device_id, s_link_generation, seq, s_cap_bound_key); }
#endif
        H_GIVE(s_stop_sem);
    } else if (s_stop_press_last == FINDER_STOP_PRESS_IGNORED) {
        s_stop_press_last = FINDER_STOP_PRESS_NOT_READY;
    }
#if FINDER_SIM_STOP_ENABLED
    if (started) {
        /* 15R4A-5 SIM-only: the request is registered with its bound
         * capability as a separate stage event (no formatting/output). */
        finder_obs_event(FINDER_OBS_SRC_CONFIG, "", "cap", stop_now_ms(),
                         "bound", "registered");
    }
    finder_obs_note_stop_press((int)s_stop_press_last,
                               (uint32_t)(started ? s_stop_ctx.generation : 0),
                               stop_now_ms());
#endif
    return started;
}

static void stop_fill_response(cJSON *root, uint8_t type, uint16_t seq,
                               bool authenticated,
                               finder_stop_response_t *rx)
{
    memset(rx, 0, sizeof(*rx));
    rx->frame_is_resp = (type == LINK_TYPE_RESP);
    rx->authenticated = authenticated;
    rx->seq = seq;
    const cJSON *status = cJSON_GetObjectItem(root, "status");
    if (cJSON_IsNumber(status)) {
        rx->status = status->valueint;
    }
    const cJSON *body = cJSON_GetObjectItem(root, "body");
    if (!cJSON_IsObject(body)) {
        return;
    }
    rx->gateway_ok = cJSON_IsTrue(cJSON_GetObjectItem(body, "ok"));
    const cJSON *result = cJSON_GetObjectItem(body, "result");
    if (!cJSON_IsObject(result)) {
        return;
    }
    rx->has_result = true;
    const cJSON *item = cJSON_GetObjectItem(result, "accepted");
    if (cJSON_IsTrue(item) || cJSON_IsFalse(item)) {
        rx->has_accepted = true;
        rx->accepted = cJSON_IsTrue(item);
    }
    item = cJSON_GetObjectItem(result, "stopped");
    if (cJSON_IsTrue(item) || cJSON_IsFalse(item)) {
        rx->has_stopped = true;
        rx->stopped = cJSON_IsTrue(item);
    }
    item = cJSON_GetObjectItem(result, "link_generation");
    if (cJSON_IsNumber(item)) {
        double value = item->valuedouble;
        if (isfinite(value) && value >= 0.0 && value <= 4294967295.0 &&
            (double)(uint32_t)value == value) {
            rx->has_link_generation = true;
            rx->link_generation = (uint32_t)value;
        }
    }
    item = cJSON_GetObjectItem(result, "stop_id");
    if (cJSON_IsString(item)) {
        rx->stop_id = item->valuestring;
    }
    item = cJSON_GetObjectItem(result, "device_id");
    if (cJSON_IsString(item)) {
        rx->device_id = item->valuestring;
    }
    item = cJSON_GetObjectItem(result, "session_id");
    if (cJSON_IsString(item)) {
        rx->session_id = item->valuestring;
    }
    item = cJSON_GetObjectItem(result, "state");
    if (cJSON_IsString(item)) {
        rx->state_text = item->valuestring;
    }
}

static bool usb_link_stop_handle_response(uint8_t type, uint16_t seq,
                                           bool authenticated,
                                           const char *text)
{
    if (s_stop_lock == NULL || type != LINK_TYPE_RESP || text == NULL) {
        return false;
    }
    H_TAKE(s_stop_lock, portMAX_DELAY);
    bool wanted = s_stop_ctx.active &&
                  s_stop_ctx.state == FINDER_STOP_REQUESTED &&
                  seq == s_stop_ctx.seq;
    H_GIVE(s_stop_lock);
#ifdef HOST_RT_HOOKS
    if (wanted) { extern long host_stop_route_hits; host_stop_route_hits++; }
#endif
    if (!wanted) {
        return false;
    }
#ifdef HOST_RT_HOOKS
    host_reply_stamp(1, (int)seq);
#endif
#if FINDER_SIM_STOP_ENABLED
    /* 15R4A-5 SIM-only: an authenticated frame for the awaiting STOP seq
     * reached the response path (the uplink verdict itself follows below). */
    finder_obs_event(FINDER_OBS_SRC_LINK_RX, "", "resp_uplink", stop_now_ms(),
                     authenticated ? "arrived" : "unauthenticated", "");
#endif
    cJSON *root = cJSON_Parse(text);
    if (root == NULL) {
        return true;
    }
    finder_stop_response_t rx;
    stop_fill_response(root, type, seq, authenticated, &rx);
    finder_stop_rx_result_t applied = FINDER_STOP_RX_IGNORED;
    H_TAKE(s_stop_lock, portMAX_DELAY);
    /* Phase 15R3: the final judgement uses the monotonic time read here,
     * under the state lock at commit time.  A frame that arrived before the
     * deadline but was parsed or waited for the lock past it is judged at
     * this moment.  Tokens for an auth-failed frame, another generation or
     * another operation never change the current operation (IGNORED, no
     * publish, no notify). */
    if (s_stop_ctx.active && s_stop_ctx.state == FINDER_STOP_REQUESTED &&
        seq == s_stop_ctx.seq) {
        applied = finder_stop_apply_response(&s_stop_ctx, &rx, stop_now_ms());
#ifdef HOST_RT_HOOKS
        { extern long host_stop_resp_applied; if (applied != FINDER_STOP_RX_IGNORED) host_stop_resp_applied++; }
        if (applied != FINDER_STOP_RX_IGNORED) host_reply_stamp(2, (int)seq);
#endif
#if defined(HOST_RT_HOOKS)
        if (host_cap_obs.step_hook != NULL) host_cap_obs.step_hook("stop_resp_apply", "enter");
#endif
        if (applied != FINDER_STOP_RX_IGNORED || s_stop_ctx.expired_committed) {
#if FINDER_SIM_STOP_ENABLED
            /* 15R4A-5: an expired request is committed at the absolute
             * deadline (the late frame cannot change it). */
            int64_t obs_ms = stop_now_ms();
            if (applied == FINDER_STOP_RX_IGNORED &&
                s_stop_ctx.expired_committed &&
                obs_ms > s_stop_ctx.deadline_ms) {
                obs_ms = s_stop_ctx.deadline_ms;
            }
            {
                /* short alias result: the reason stays in the parenthetical
                 * result column within FINDER_OBS_RESULT_MAX */
                const char *obs_res = applied == FINDER_STOP_RX_ACCEPTED ? "accepted" :
                                      (applied == FINDER_STOP_RX_UNAVAILABLE ? "unavailable" : "expired");
                (void)finder_obs_event(FINDER_OBS_SRC_LINK_RX, "", "resp_apply",
                                       obs_ms, obs_res, "");
            }
#endif
            stop_publish_locked();
        } else {
#if FINDER_SIM_STOP_ENABLED
            /* A response for the awaiting STOP was rejected as a whole
             * (wrong stop_id/session/link_generation/state/status): the
             * operation stays REQUESTED, the rejection is its own event. */
            if (s_stop_ctx.active && s_stop_ctx.state == FINDER_STOP_REQUESTED &&
                seq == s_stop_ctx.seq) {
                finder_obs_note_stop_resp(false, "mismatch", stop_now_ms());
            }
#endif
        }
    }
    H_GIVE(s_stop_lock);
    cJSON_Delete(root);
    if (applied != FINDER_STOP_RX_IGNORED && s_stop_done_sem != NULL) {
        H_GIVE(s_stop_done_sem);
    }
    return true;
}

static void usb_link_stop_task(void *arg)
{
#ifdef HOST_RT_HOOKS
    if (s_host_blocking_enabled) {
        host_task_enter();
        { extern long host_stop_task_entered; host_stop_task_entered++; }
    }
#endif
    (void)arg;
    while (true) {
        /* Phase 15R4A-2: the STOP worker is the single writer for STOP frames
         * and, when no STOP is queued, also serves the queued capability
         * challenge TX (one bounded, signed, read-only request).  While a STOP
         * request is being awaited it serves the challenge TX between
         * bounded waits, so a challenge can neither block a STOP nor the RX
         * task. */
        if (xSemaphoreTake(s_stop_sem, 0) != pdTRUE) {
            usb_link_sim_cap_tx_service(FINDER_SIM_CAP_TX_IDLE_WAIT_MS);
            TickType_t wait = pdMS_TO_TICKS(FINDER_SIM_CAP_TX_IDLE_WAIT_MS);
            /* 15R4A-2: a STOP queued while this worker sat in the bounded
             * idle wait is handed to the blocked xSemaphoreTake itself
             * (FreeRTOS transfers the token to the waking task, so the take
             * returns pdTRUE).  The earlier follow-up take(s_stop_sem, 0)
             * always saw an empty semaphore for a handed-off token and
             * discarded the STOP; the blocking take's result is now the
             * admission.  An expired wait (pdFALSE) just re-polls, so a
             * queued STOP is picked up by the top-of-loop take within one
             * idle-wait period even if the give raced the timeout. */
            if (xSemaphoreTake(s_stop_sem, wait) != pdTRUE) {
                continue;
            }
        }
        while (xSemaphoreTake(s_stop_done_sem, 0) == pdTRUE) {
        }
        /* Deadline policy (Phase 15R3): an expired request is already
         * Unconfirmed and must not be sent. */
        H_TAKE(s_stop_lock, portMAX_DELAY);
        usb_link_stop_settle_locked();
        H_GIVE(s_stop_lock);
        char stop_id[FINDER_STOP_ID_BUF];
        char session[FINDER_STOP_SESSION_BUF];
        uint32_t generation = 0;
        uint32_t link_generation = 0;
        uint16_t seq = 0;
        bool have = false;
        char stop_key[FINDER_STOP_ID_BUF] = "";
        H_TAKE(s_stop_lock, portMAX_DELAY);
        if (s_stop_ctx.active && s_stop_ctx.state == FINDER_STOP_REQUESTED) {
            snprintf(stop_id, sizeof(stop_id), "%s", s_stop_ctx.stop_id);
            snprintf(session, sizeof(session), "%s", s_stop_ctx.session_id);
            generation = s_stop_ctx.generation;
            link_generation = s_stop_ctx.link_generation;
            seq = s_stop_ctx.seq;
            snprintf(stop_key, sizeof(stop_key), "%s", s_stop_frame_key);
            have = true;
        }
        H_GIVE(s_stop_lock);
        if (!have) {
            continue;
        }
        size_t request_len = finder_stop_format_request_ex(
            s_stop_json, sizeof(s_stop_json), s_device_id, stop_id, session,
            link_generation, stop_key);
        size_t id_len = strlen(s_device_id);
        size_t body_len = 1 + id_len + request_len;
        if (request_len == 0 || body_len > sizeof(s_stop_body)) {
            H_TAKE(s_stop_lock, portMAX_DELAY);
            if (s_stop_ctx.generation == generation &&
                s_stop_ctx.active &&
                s_stop_ctx.state == FINDER_STOP_REQUESTED) {
                s_stop_ctx.state = FINDER_STOP_UNAVAILABLE;
                s_stop_ctx.active = false;
                snprintf(s_stop_ctx.reason, sizeof(s_stop_ctx.reason), "%s",
                         "request_too_large");
                stop_publish_locked();
#if FINDER_SIM_STOP_ENABLED
                finder_obs_note_stop_final(FINDER_STOP_UNAVAILABLE,
                                           "request_too_large", stop_now_ms());
#endif
            }
            H_GIVE(s_stop_lock);
            continue;
        }
        bool current = false;
        H_TAKE(s_stop_lock, portMAX_DELAY);
        current = s_stop_ctx.generation == generation &&
                  s_stop_ctx.active &&
                  s_stop_ctx.state == FINDER_STOP_REQUESTED &&
                  s_stop_ctx.seq == seq &&
                  s_stop_ctx.link_generation == link_generation &&
                  s_stop_ctx.link_generation == s_link_generation &&
                  strcmp(s_stop_ctx.session_id, session) == 0 &&
                  sim_cap_bound_locked();
        H_GIVE(s_stop_lock);
        if (!current) {
            continue;
        }
        s_stop_body[0] = (uint8_t)id_len;
        memcpy(s_stop_body + 1, s_device_id, id_len);
        memcpy(s_stop_body + 1 + id_len, s_stop_json, request_len);
        finder_tx_result_t tx = send_frame(LINK_TYPE_REQ, seq, 0,
                                           s_stop_body, body_len, true, true);
#ifdef HOST_RT_HOOKS
        { extern int host_capdbg; extern void host_tx_note_tag(const char *tag);
          if (tx == FINDER_TX_OK) { extern void host_tx_stop_sent_hook(int task_id, int seq); host_cap_obs.last_tx_writer = host_hook_task_id(); host_tx_note_tag("stop"); host_tx_stop_sent_hook(host_hook_task_id() >= 0 ? host_hook_task_id() : 0, (int)seq); }
          if (host_capdbg) { fprintf(stderr, "CAPDBG stopworker sent stop seq=%u tx=%d last_writer=%d t=%lld\n", (unsigned)seq, (int)tx, host_cap_obs.last_tx_writer, (long long)stop_now_ms()); fflush(stderr); } }
#endif
#if FINDER_SIM_STOP_ENABLED
        if (tx == FINDER_TX_OK) {
            finder_obs_note_stop_sent(stop_now_ms());
        } else {
            finder_obs_note_stop_send_failed("tx_failed", stop_now_ms());
        }
#endif
        if (tx != FINDER_TX_OK) {
            H_TAKE(s_stop_lock, portMAX_DELAY);
            if (s_stop_ctx.generation == generation &&
                s_stop_ctx.active &&
                s_stop_ctx.state == FINDER_STOP_REQUESTED) {
                s_stop_ctx.state = FINDER_STOP_UNAVAILABLE;
                s_stop_ctx.active = false;
                snprintf(s_stop_ctx.reason, sizeof(s_stop_ctx.reason), "%s",
                         "send_failed");
                stop_publish_locked();
#if FINDER_SIM_STOP_ENABLED
                finder_obs_note_stop_final(FINDER_STOP_UNAVAILABLE,
                                           "send_failed", stop_now_ms());
#endif
            }
            H_GIVE(s_stop_lock);
            continue;
        }
        /* Keep receiving while waiting for the bound response; never resend. */
        while (true) {
            int64_t now = stop_now_ms();
            int64_t remain = 0;
            bool still_requested = false;
            H_TAKE(s_stop_lock, portMAX_DELAY);
            if (s_stop_ctx.generation == generation &&
                s_stop_ctx.active &&
                s_stop_ctx.state == FINDER_STOP_REQUESTED) {
                remain = s_stop_ctx.deadline_ms - now;
                if (remain <= 0) {
                    /* Judge at the absolute deadline; the commit moment is
                     * >= deadline either way. */
                    (void)finder_stop_timeout(&s_stop_ctx,
                                              s_stop_ctx.deadline_ms);
#if FINDER_SIM_STOP_ENABLED
                    finder_obs_note_stop_final(FINDER_STOP_UNCONFIRMED,
                                               "timeout", s_stop_ctx.deadline_ms);
#endif
                    stop_publish_locked();
                } else {
                    still_requested = true;
                }
            }
            H_GIVE(s_stop_lock);
            if (!still_requested) {
                break;
            }
            if (remain > 1000) {
                remain = 1000;
            }
            /* A STOP reply wait never blocks the read-only challenge TX. */
#ifdef HOST_RT_HOOKS
            /* Host-only observation hook (raw-frame harness); never in firmware. */
            { extern void host_tx_service_try_hook(void); host_tx_service_try_hook(); }
#endif
            usb_link_sim_cap_tx_service(0);
            (void)xSemaphoreTake(s_stop_done_sem, pdMS_TO_TICKS(remain));
        }
    }
}

#else /* !FINDER_SIM_STOP_ENABLED */

bool usb_link_stop_press(void) { return false; }
bool usb_link_stop_active(void) { return false; }
bool usb_link_stop_available(void) { return false; }
bool usb_link_sync_available(void) { return false; }
bool usb_link_sim_capability(usb_link_sim_capability_t *out)
{
    if (out != NULL) {
        memset(out, 0, sizeof(*out));
    }
    return false;
}
uint32_t usb_link_link_generation(void) { return 0; }
finder_stop_press_result_t usb_link_stop_last_result(void) { return FINDER_STOP_PRESS_IGNORED; }
void usb_link_stop_status(usb_link_stop_status_t *out)
{
    if (out != NULL) {
        memset(out, 0, sizeof(*out));
        out->state = FINDER_STOP_IDLE;
    }
}
void usb_link_stop_ui_observed(uint32_t generation) { (void)generation; }

#endif

/* ---- inbound frames ---- */

static void handle_payload(const uint8_t *payload, size_t len, const link_rx_timing_t *timing)
{
#ifdef HOST_RT_HOOKS
    { extern int host_capdbg;
      if (host_capdbg) { extern int64_t host_now_ms(void); fprintf(stderr, "CAPDBG handle_payload enter t=%lld\n", (long long)host_now_ms()); fflush(stderr); } }
#endif
    (void)timing;
    int64_t perf_crc_us = 0;
    int64_t perf_hmac_us = 0;
    if (len < HEADER_LEN + CRC_LEN) {
        return;
    }
    uint32_t expected_crc = get_u32(payload + len - CRC_LEN);
#if FINDER_PERF_DIAG_ENABLED
    int64_t perf_crc_start_us = esp_timer_get_time();
#endif
    uint32_t actual_crc = crc32_ieee(payload, len - CRC_LEN);
#if FINDER_PERF_DIAG_ENABLED
    perf_crc_us = esp_timer_get_time() - perf_crc_start_us;
#endif
    if (actual_crc != expected_crc) {
        ESP_LOGW(TAG, "CRC mismatch");
        return;
    }
    int64_t rx_now_ms = esp_timer_get_time() / 1000;
    s_last_rx_ms = rx_now_ms;
    uint8_t type = payload[0];
    uint16_t seq = get_u16(payload + 1);
    uint8_t flags = payload[3];
#if FINDER_SIM_STOP_ENABLED
    bool frame_authenticated = false;
#endif
    const uint8_t *body = payload + HEADER_LEN;
    size_t body_len = len - HEADER_LEN - CRC_LEN;
    if (flags & LINK_FLAG_AUTH) {
        if (!s_has_secret || body_len < TAG_LEN) {
            ESP_LOGW(TAG, "unexpected authenticated frame");
#if FINDER_SIM_STOP_ENABLED
            if (type == LINK_TYPE_RESP && !s_has_secret) {
                (void)usb_link_stop_handle_response(type, seq, false, NULL);
            }
#endif
            return;
        }
        uint8_t tag[TAG_LEN];
#if FINDER_PERF_DIAG_ENABLED
        int64_t perf_hmac_start_us = esp_timer_get_time();
#endif
        int tag_rc = hmac_tag(payload, len - CRC_LEN - TAG_LEN, tag);
#if FINDER_PERF_DIAG_ENABLED
        perf_hmac_us = esp_timer_get_time() - perf_hmac_start_us;
#endif
        if (tag_rc != 0) {
            /* R10: compute failure discards the frame; never compare a zeroed tag. */
            ESP_LOGW(TAG, "auth tag unavailable; frame dropped");
#if FINDER_SIM_STOP_ENABLED
            if (type == LINK_TYPE_RESP) {
                (void)usb_link_stop_handle_response(type, seq, false, NULL);
            }
#endif
            return;
        }
        if (memcmp(tag, payload + len - CRC_LEN - TAG_LEN, TAG_LEN) != 0) {
            ESP_LOGW(TAG, "tag mismatch");
#if FINDER_SIM_STOP_ENABLED
            /* Phase 15R3: an auth-failed RESP for the awaiting seq ends that
             * operation as Unconfirmed (never success); other seqs and other
             * frame types change nothing. */
            if (type == LINK_TYPE_RESP) {
                (void)usb_link_stop_handle_response(type, seq, false, NULL);
            }
#endif
            return;
        }
#if FINDER_SIM_STOP_ENABLED
        frame_authenticated = true;
#endif
        body_len -= TAG_LEN;
    }
    if (type == LINK_TYPE_BIN) {
        if (body_len < 2) {
            return;
        }
        size_t meta_len = get_u16(body);
        if (meta_len >= 1000 || 2 + meta_len > body_len) {
            return;
        }
        static char meta[1000];
        memcpy(meta, body + 2, meta_len);
        meta[meta_len] = '\0';
        bool deliver = false;
        if (s_pending_lock != NULL) {
            H_TAKE(s_pending_lock, portMAX_DELAY);
            if (s_pending_active && seq == s_pending_seq && s_pending_out != NULL) {
#if FINDER_PERF_DIAG_ENABLED
                perf_note_rx_locked(seq, perf_crc_us, perf_hmac_us, timing);
#endif
                /* Deliver binary data only for the request that is still
                 * pending; a late frame after a timeout is dropped.
                 * Phase 15R4A-1: metadata is copied only when it fits the
                 * descriptor's real capacity; otherwise the frame is a local
                 * error (status = -1, empty body) and the callback is not
                 * invoked - never a truncated metadata success. */
                bool meta_ok = resp_body_copy(s_pending_out->body,
                                              s_pending_out->body_cap,
                                              meta, meta_len);
                if (!meta_ok) {
                    s_pending_status = ESP_ERR_INVALID_SIZE;
                    s_pending_out->status = -1;
                    if (s_pending_out->body != NULL && s_pending_out->body_cap > 0) {
                        s_pending_out->body[0] = '\0';
                    }
                } else {
                    s_pending_status = ESP_OK;
                    s_pending_out->status = 200;
                }
                s_last_ok_rx_ms = rx_now_ms;
                s_pending_done = true;
#ifdef HOST_RT_HOOKS
                { extern long host_ordinary_resp_completed; extern long host_ordinary_resp_with_pending;
                  host_ordinary_resp_completed++; if (s_pending_active) host_ordinary_resp_with_pending++;
                  if (host_cap_obs.step_hook != NULL) host_cap_obs.step_hook("resp_complete", "enter"); }
#endif
                deliver = (s_bin_cb != NULL);
                if (!meta_ok) {
                    deliver = false;   /* truncated metadata: never a success */
                }
                H_GIVE(s_resp_sem);
            }
            H_GIVE(s_pending_lock);
        }
        if (deliver) {
            s_bin_cb(meta, body + 2 + meta_len, body_len - 2 - meta_len);
        }
        return;
    }
    if (body_len >= LINK_RESP_BODY_MAX) {
        ESP_LOGW(TAG, "frame too large: %u", (unsigned)body_len);
        return;
    }
    /* Phase 14R1: 8 KiB text buffer is preallocated in PSRAM; only link_task
     * calls handle_payload.  Drop the frame safely if the pool is absent. */
    if (s_rx_text == NULL || body_len >= LINK_RESP_BODY_MAX) {
        return;
    }
    char *text = s_rx_text;
    memcpy(text, body, body_len);
    text[body_len] = '\0';

#ifdef HOST_RT_HOOKS
    { extern int host_capdbg; extern long host_rx_reads;
      if (host_capdbg) { fprintf(stderr, "CAPDBG frame type=%u seq=%u flags=%u t=%lld reads=%ld\n", (unsigned)type, (unsigned)seq, (unsigned)flags, (long long)host_now_ms(), host_rx_reads); fflush(stderr); } }
#endif
    if (type == LINK_TYPE_EVENT) {
        handle_event(text);
        return;
    }
    if (type == LINK_TYPE_RESP) {
#if defined(HOST_RT_HOOKS) && FINDER_SIM_STOP_ENABLED
        { extern int host_capdbg; extern long host_rx_reads; if (host_capdbg) { fprintf(stderr, "CAPDBG resp route type=%u seq=%u flags=%u hello_seq=%u pend_active=%d pend_seq=%u auth=%d has_secret=%d state=%d t=%lld reads=%ld\n", (unsigned)type, (unsigned)seq, (unsigned)flags, (unsigned)s_pending_hello_seq, (int)s_pending_active, (unsigned)s_pending_seq, (int)frame_authenticated, (int)s_has_secret, (int)s_state, (long long)host_now_ms(), host_rx_reads); fflush(stderr); } }
#endif
        if (seq == s_pending_hello_seq && (flags & LINK_FLAG_AUTH) == 0) {
            /* The HELLO reply is never authenticated.  Once paired, only the
             * newest HELLO seq is answered; a seq that was reused by a later
             * ordinary request is consumed there, never by the HELLO path. */
            bool hello_ok = !s_has_secret;
            if (!hello_ok) {
                H_TAKE(s_pending_lock, portMAX_DELAY);
                bool hello_stale = s_pending_active && seq == s_pending_seq;
                H_GIVE(s_pending_lock);
                hello_ok = !hello_stale;
            }
            if (hello_ok) {
                handle_hello_reply(text);
                return;
            }
        }
#if FINDER_SIM_STOP_ENABLED
        if (usb_link_sim_cap_on_resp(type, seq, frame_authenticated, text)) {
            /* Capability negotiation reply: bound to its own request and
             * never delivered to the ordinary request slot. */
            #ifdef HOST_RT_HOOKS
            host_cap_obs.cap_on_resp_took++;
            #endif
            return;
        }
        {
#ifdef HOST_RT_HOOKS
            if (host_cap_obs.step_hook != NULL) host_cap_obs.step_hook("resp_route", "enter");
#endif
            int stop_took = usb_link_stop_handle_response(type, seq, frame_authenticated,
                                          text) ? 1 : 0;
#ifdef HOST_RT_HOOKS
            host_cap_obs.stop_filter_calls++;
            if (stop_took) { host_cap_obs.stop_filter_took++; return; }
#endif
            if (stop_took) {
                return;
            }
        }
#endif
        if (s_pending_lock != NULL) {
            H_TAKE(s_pending_lock, portMAX_DELAY);
#ifdef HOST_RT_HOOKS
            { extern long host_rx_reads; extern int host_capdbg; if (host_capdbg) { fprintf(stderr, "CAPDBG ord-resp type=%u seq=%u pend_active=%d pend_seq=%u t=%lld reads=%ld\n", (unsigned)type, (unsigned)seq, (int)s_pending_active, (unsigned)s_pending_seq, (long long)host_now_ms(), host_rx_reads); fflush(stderr); } }
#endif
            if (s_pending_active && seq == s_pending_seq && s_pending_out != NULL) {
                #ifdef HOST_RT_HOOKS
                host_cap_obs.on_resp_ord_slot++;
                #endif
#if FINDER_PERF_DIAG_ENABLED
                perf_note_rx_locked(seq, perf_crc_us, perf_hmac_us, timing);
#endif
                /* Phase 15R4A-1: the whole reply body must fit the
                 * descriptor's real capacity.  Any overflow, parse failure
                 * or malformed body resets the descriptor (status -1, empty
                 * body) and wakes the waiter with a local error; a truncated
                 * or stale body never enters a success path. */
                s_pending_status = ESP_ERR_INVALID_SIZE;
                s_pending_out->status = -1;
                if (s_pending_out->body != NULL && s_pending_out->body_cap > 0) {
                    s_pending_out->body[0] = '\0';
                }
                cJSON *root = cJSON_Parse(text);
                if (root != NULL && cJSON_IsObject(root)) {
                    const cJSON *status = cJSON_GetObjectItem(root, "status");
                    const cJSON *resp_body = cJSON_GetObjectItem(root, "body");
                    bool have_status = cJSON_IsNumber(status) && !cJSON_IsNull(status);
                    char *printed = NULL;
                    size_t printed_len = 0;
                    bool have_body = (resp_body != NULL);
                    bool ok = have_status;
                    if (have_body) {
                        printed = cJSON_PrintUnformatted(resp_body);
                        ok = (printed != NULL);
                        if (ok) {
                            printed_len = strlen(printed);
                            ok = resp_body_copy(s_pending_out->body,
                                                s_pending_out->body_cap,
                                                printed, printed_len);
                        }
                    } else {
                        ok = ok && resp_body_copy(s_pending_out->body,
                                                  s_pending_out->body_cap,
                                                  NULL, 0);
                    }
                    if (ok && have_status) {
                        s_pending_out->status = status->valueint;
                        s_pending_status = ESP_OK;
                        if (status->valueint == 401) {
                            s_last_auth_error_ms = rx_now_ms;
                        } else if (status->valueint > 0) {
                            s_last_ok_rx_ms = rx_now_ms;
                        }
                    } else {
                        s_pending_status = (printed != NULL && printed_len > 0 &&
                                            s_pending_out->body != NULL &&
                                            s_pending_out->body_cap > 0 &&
                                            printed_len >= s_pending_out->body_cap)
                                               ? ESP_ERR_INVALID_SIZE
                                               : ESP_ERR_NOT_FINISHED;
                        s_pending_out->status = -1;
                        if (s_pending_out->body != NULL && s_pending_out->body_cap > 0) {
                            s_pending_out->body[0] = '\0';
                        }
                    }
                    if (printed != NULL) {
                        cJSON_free(printed);
                    }
                    cJSON_Delete(root);
                } else {
                    s_pending_status = ESP_ERR_NOT_FINISHED;
                    s_pending_out->status = -1;
                    if (s_pending_out->body != NULL && s_pending_out->body_cap > 0) {
                        s_pending_out->body[0] = '\0';
                    }
                    if (root != NULL) {
                        cJSON_Delete(root);
                    }
                }
                s_pending_done = true;
#ifdef HOST_RT_HOOKS
                { extern long host_ordinary_resp_completed; extern long host_ordinary_resp_with_pending;
                  host_ordinary_resp_completed++; if (s_pending_active) host_ordinary_resp_with_pending++; }
                { extern int host_capdbg; extern long host_rx_reads; extern long long host_now_ms(void);
                  if (host_capdbg) { fprintf(stderr, "CAPDBG give w=resp t=%lld reads=%ld\n", host_now_ms(), host_rx_reads); fflush(stderr); } }
#endif
                H_GIVE(s_resp_sem);
            }
            /* Phase 15R4A-1/2: any other valid RESP frame (late/stale seq,
             * a retired challenge seq, or no pending request) is dropped
             * here and never touches the descriptor of the current or next
             * request. */
            H_GIVE(s_pending_lock);
        }
        return;
    }
    /* BIN frames are added with the preview milestone. */
    (void)perf_crc_us;
    (void)perf_hmac_us;
    ESP_LOGD(TAG, "frame type %u len %u ignored", type, (unsigned)body_len);
}

static void link_task(void *arg)
{
    (void)arg;
#ifdef HOST_RT_HOOKS
    if (s_host_blocking_enabled) {
        host_task_enter();
    }
#endif
    uint8_t chunk[512];
    if (s_rx_encoded == NULL || s_rx_decoded == NULL || s_rx_text == NULL) {
        ESP_LOGE(TAG, "link buffers unavailable");
        finder_health_mark_failed(FINDER_RES_USB_LINK);
        vTaskDelete(NULL);
        return;
    }
    s_rx_encoded_len = 0;
    send_hello();
    TickType_t last_hello = xTaskGetTickCount();
    int64_t frame_start_us = 0;
    while (true) {
        /* Until paired, re-announce periodically: the host may open the CDC
         * port after boot, and a pairing code may expire while on screen. */
        bool hello_due = usb_link_state() != LINK_STATE_PAIRED &&
            (xTaskGetTickCount() - last_hello) > pdMS_TO_TICKS(2000);
#if FINDER_SIM_STOP_ENABLED
        /* SIM-only: refresh relay session id while paired so a relay restart
         * or link reset is learned before a later STOP. */
        if (!hello_due &&
            (xTaskGetTickCount() - last_hello) > pdMS_TO_TICKS(3000)) {
            hello_due = true;
        }
#endif
        if (hello_due) {
            last_hello = xTaskGetTickCount();
            send_hello();
        }
#if FINDER_SIM_STOP_ENABLED
        /* Phase 15R4A-2: the link task never waits for a challenge reply.
         * It only advances the non-blocking state (deadline -> backoff) and
         * may queue one read-only challenge; the TX is served by the STOP
         * worker and the reply is consumed by this RX path. */
        usb_link_sim_cap_tick();
        usb_link_sim_cap_negotiate();
#ifdef HOST_RT_HOOKS
        /* Host-only test hook (15R4A-2): lets the harness reach the link
         * task idle point (e.g. to inject a link/auth fault). */
        { extern void host_link_idle_hook(void); host_link_idle_hook(); }
#endif
#endif
        /* R07: after data arrives keep reading in bounded bursts (same
         * 512-byte chunks), then yield briefly; with no data wait 4 ms so
         * an idle link is never busy-polled. */
        bool burst_had_data = false;
        int64_t burst_start_us = esp_timer_get_time();
        uint32_t burst_bytes = 0;
        while (true) {
            size_t received = 0;
#ifdef HOST_RT_HOOKS
            if (s_host_blocking_enabled) {
                host_task_rx_wait();
            }
#endif
            esp_err_t err = tinyusb_cdcacm_read(TINYUSB_CDC_ACM_0, chunk,
                                                sizeof(chunk), &received);
            bool got = (err == ESP_OK && received > 0);
            if (got) {
                burst_had_data = true;
                burst_bytes += (uint32_t)received;
#if FINDER_PERF_DIAG_ENABLED
                int64_t chunk_us = esp_timer_get_time();
#else
                int64_t chunk_us = 0;
#endif
                for (size_t i = 0; i < received; i++) {
                    uint8_t value = chunk[i];
                    if (value == 0) {
                        if (s_rx_encoded_len > 0) {
#if FINDER_PERF_DIAG_ENABLED
                            int64_t perf_cobs_start_us = esp_timer_get_time();
#endif
                            size_t decoded_len = MAX_FRAME_BODY;
                            int cobs_rc = cobs_decode(s_rx_encoded, s_rx_encoded_len,
                                                      s_rx_decoded, &decoded_len);
                            link_rx_timing_t timing;
                            timing.frame_start_us = frame_start_us;
#if FINDER_PERF_DIAG_ENABLED
                            int64_t frame_complete_us = esp_timer_get_time();
                            timing.frame_complete_us = frame_complete_us;
                            timing.cobs_us = perf_clamp_us(frame_complete_us - perf_cobs_start_us);
#else
                            timing.frame_complete_us = 0;
                            timing.cobs_us = 0;
#endif
                            if (cobs_rc == 0) {
#ifdef HOST_RT_HOOKS
                                host_rx_frame_hook(s_rx_decoded, decoded_len);
                                host_echo_shadow_add(s_rx_decoded, decoded_len);
#if FINDER_SIM_STOP_ENABLED
                                s_host_frame_size = decoded_len;
#endif
#endif
                                handle_payload(s_rx_decoded, decoded_len, &timing);
                            }
                            frame_start_us = 0;
                            s_rx_encoded_len = 0;
                        }
                    } else if (s_rx_encoded_len < RX_ENCODED_MAX) {
                        if (s_rx_encoded_len == 0) {
                            frame_start_us = chunk_us;
                        }
                        s_rx_encoded[s_rx_encoded_len++] = value;
                    } else {
                        frame_start_us = 0;
                        s_rx_encoded_len = 0;
                    }
                }
            }
            uint32_t last_bytes = got ? (uint32_t)received : 0u;
            if (!finder_rx_budget_continue(burst_bytes, last_bytes,
                                           esp_timer_get_time() - burst_start_us,
                                           FINDER_RX_BURST_MAX_BYTES,
                                           FINDER_RX_BURST_MAX_US)) {
                break;
            }
        }
        (void)frame_start_us;
#ifdef HOST_RT_HOOKS
#endif
        /* Re-announce after a host re-enumeration / long silence. */
        H_DELAY(pdMS_TO_TICKS(burst_had_data ? FINDER_RX_BURST_YIELD_TICKS
                                                : FINDER_RX_IDLE_DELAY_MS));
    }
}

#if defined(HOST_RT_HOOKS) && FINDER_SIM_STOP_ENABLED
/* Host-only observation probes for the SIM raw-frame harness: SIM-only
 * read-only snapshots used by the CAPSNAP / CAPOBS harness commands.  Never
 * part of a firmware build.  The raw-frame harness TU declares the same
 * struct layout before including this file; harnesses that do not use the
 * snapshots (the r0 shim) only get empty stubs below. */
#if defined(HOST_RT_CAP_SNAPSHOT)
int usb_link_host_cap_guard_dirty(void)
{
    int n = 0;
    const unsigned char *p = (const unsigned char *)s_rx_text;
    if (p == NULL || !host_resp_cap_override) return -1;
    for (int i = 0; i < 4; i++) { if (p[host_resp_cap_override + i] != 0) n++; }
    return n;
}
void host_link_sim_inject_auth_fail(void)
{
    s_has_secret = false;
    sim_cap_clear("auth_failed");
}
void usb_link_host_cap_snapshot(usb_link_host_cap_t *out)
{
    if (out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    out->stop = s_cap_stop;
    out->sync = s_cap_sync;
    out->epoch = s_cap_epoch;
    out->declared_epoch = s_cap_declared_epoch;
    out->link_generation = s_cap_link_generation;
    out->diag_seq = s_cap_diag_seq;
    out->fail_streak = s_cap_fail_streak;
    out->next_attempt_ms = s_cap_next_attempt_ms;
    out->pending_seq = s_pending_seq;
    out->pending_active = s_pending_active ? 1 : 0;
    out->pending_hello_seq = s_pending_hello_seq;
    out->seq_counter = s_seq_counter;
    out->state = (int)s_state;
    out->has_secret = s_has_secret ? 1 : 0;
    out->session_set = s_cap_session_id[0] != '\0' ? 1 : 0;
    out->bound_key_set = s_cap_bound_key[0] != '\0' ? 1 : 0;
    out->frame_key_set = s_cap_frame_key[0] != '\0' ? 1 : 0;
    out->stop_ctx_state = (int)s_stop_ctx.state;
    out->stop_ctx_active = s_stop_ctx.active ? 1 : 0;
    out->stop_ctx_seq = s_stop_ctx.seq;
    out->stop_ctx_deadline_ms = s_stop_ctx.deadline_ms;
    out->stop_ctx_generation = s_stop_ctx.generation;
    snprintf(out->stop_ctx_reason, sizeof(out->stop_ctx_reason), "%s", s_stop_ctx.reason[0] ? s_stop_ctx.reason : "-");
    out->link_down = s_link_generation;
}
void usb_link_host_set_blocking(bool enabled)
{
    s_host_blocking_enabled = enabled;
}
void host_cap_lock_free_snapshot(usb_link_host_cap_t *out)
{
    if (out == NULL) return;
    usb_link_host_cap_t cs;
    memset(&cs, 0, sizeof(cs));
    cs.stop = s_cap_stop;
    cs.sync = s_cap_sync;
    cs.epoch = s_cap_epoch;
    cs.declared_epoch = s_cap_declared_epoch;
    cs.link_generation = s_link_generation;
    cs.diag_seq = s_cap_diag_seq;
    cs.cap_state = s_cap_state;
    cs.cap_deadline_ms = s_cap_deadline_ms;
    cs.cap_try_gen = s_cap_try_link_generation;
    for (int i = 0; i < 4; i++) cs.cap_retired[i] = s_cap_retired[i];
    cs.fail_streak = s_cap_fail_streak;
    cs.next_attempt_ms = s_cap_next_attempt_ms;
    cs.pending_seq = s_pending_seq;
    cs.pending_active = s_pending_active ? 1 : 0;
    cs.pending_hello_seq = s_pending_hello_seq;
    cs.seq_counter = s_seq_counter;
    cs.state = (int)s_state;
    cs.has_secret = s_has_secret ? 1 : 0;
    cs.session_set = s_cap_session_id[0] != '\0' ? 1 : 0;
    cs.bound_key_set = s_cap_bound_key[0] != '\0' ? 1 : 0;
    cs.frame_key_set = s_cap_frame_key[0] != '\0' ? 1 : 0;
    cs.stop_ctx_state = (int)s_stop_ctx.state;
    cs.stop_ctx_active = s_stop_ctx.active ? 1 : 0;
    cs.stop_ctx_seq = s_stop_ctx.seq;
    cs.stop_ctx_deadline_ms = s_stop_ctx.deadline_ms;
    cs.stop_ctx_generation = s_stop_ctx.generation;
    snprintf(cs.stop_ctx_reason, sizeof(cs.stop_ctx_reason), "%s", s_stop_ctx.reason[0] ? s_stop_ctx.reason : "-");
    cs.link_down = s_link_generation;
    cs.stop_avail = sim_cap_bound_locked() ? 1 : 0;
    cs.sync_avail = (sim_cap_bound_locked() && s_cap_sync) ? 1 : 0;
    cs.press_last = (int)s_stop_press_last;
    *out = cs;
}
void host_stop_status_lock_free(usb_link_stop_status_t *out)
{
    if (out == NULL) return;
    memset(out, 0, sizeof(*out));
    out->state = s_stop_ctx.state;
    out->generation = s_stop_ctx.generation;
}
int host_pool_object_dirty(int slot, size_t cap)
{
    if (!host_resp_cap_override || slot < 0 || slot >= LINK_RESPONSE_SLOTS ||
        s_resp_buffers[slot] == NULL) return -1;
    int n = 0;
    const unsigned char *p = (const unsigned char *)s_resp_buffers[slot];
    for (int i = 0; i < 4; i++) if (p[cap + i] != 0) n++;
    return n;
}
#else
int usb_link_host_cap_guard_dirty(void) { return -1; }
int host_pool_object_dirty(int slot, size_t cap) { (void)slot; (void)cap; return -1; }
void host_link_sim_inject_auth_fail(void) { }
#endif
#elif defined(HOST_RT_HOOKS)
int usb_link_host_cap_guard_dirty(void) { return -1; }
int host_pool_object_dirty(int slot, size_t cap)
{
    (void)slot; (void)cap;
    return -1;
}
void host_cap_lock_free_snapshot(usb_link_host_cap_t *out)
{
    if (out != NULL) memset(out, 0, sizeof(*out));
}
void host_stop_status_lock_free(usb_link_stop_status_t *out)
{
    if (out != NULL) memset(out, 0, sizeof(*out));
}
#endif

/* ---- public API ---- */

int usb_link_response_pool_init(void)
{
    if (s_resp_pool_inited) {
        return s_resp_pool_failed;
    }
    s_resp_pool_inited = true;
    s_resp_pool_failed = 0;
    for (int i = 0; i < LINK_RESPONSE_SLOTS; i++) {
#ifdef HOST_RT_HOOKS
        size_t host_cap = host_resp_cap_override ? host_resp_cap_override : (size_t)LINK_RESP_BODY_MAX;
        s_resp_buffers[i] = heap_caps_calloc(1, host_cap + 4, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
#else
        s_resp_buffers[i] = heap_caps_calloc(1, LINK_RESP_BODY_MAX,
                                             MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
#endif
        if (s_resp_buffers[i] == NULL) {
            s_resp_pool_failed++;
            finder_health_note_alloc_failure();
            ESP_LOGE(TAG, "response buffer %d allocation failed", i);
        }
    }
    finder_health_set_ready(FINDER_RES_RESPONSE_POOL, s_resp_pool_failed == 0);
    return s_resp_pool_failed;
}

char *usb_link_response_buffer(int slot)
{
    if (slot < 0 || slot >= LINK_RESPONSE_SLOTS) {
        return NULL;
    }
    return s_resp_buffers[slot];
}

size_t usb_link_response_capacity(int slot)
{
    if (slot < 0 || slot >= LINK_RESPONSE_SLOTS || s_resp_buffers[slot] == NULL) {
        return 0;
    }
    return (size_t)LINK_RESP_BODY_MAX;
}

/* Phase 15R4A-1: single place that sets a descriptor's capacity.  The value
 * is the real pool geometry (LINK_RESP_BODY_MAX, NUL included) for a slot
 * that actually has a buffer; a failed slot or NULL leaves the descriptor
 * unbound (status 0, body_cap 0, no body write). */
bool usb_link_response_bind(link_response_t *out, int slot)
{
    if (out == NULL) {
        return false;
    }
    out->status = 0;
    out->body = NULL;
    out->body_cap = 0;
    if (slot < 0 || slot >= LINK_RESPONSE_SLOTS || s_resp_buffers[slot] == NULL) {
        return false;
    }
    out->body = s_resp_buffers[slot];
    out->body_cap = (size_t)LINK_RESP_BODY_MAX;
    out->body[0] = '\0';
    return true;
}

int usb_link_response_pool_failed(void)
{
    return s_resp_pool_failed;
}

esp_err_t usb_link_start(void)
{
    s_state_lock = xSemaphoreCreateMutexStatic(&s_state_lock_storage);
    s_req_lock = xSemaphoreCreateMutexStatic(&s_req_lock_storage);
    s_resp_sem = xSemaphoreCreateBinaryStatic(&s_resp_sem_storage);
    s_pending_lock = xSemaphoreCreateMutexStatic(&s_pending_lock_storage);
    s_tx_lock = xSemaphoreCreateMutexStatic(&s_tx_lock_storage);
    s_seq_lock = xSemaphoreCreateMutexStatic(&s_seq_lock_storage);
#if FINDER_SIM_STOP_ENABLED
    finder_stop_tx_gate_init(&s_tx_gate);
    s_stop_lock = xSemaphoreCreateMutexStatic(&s_stop_lock_storage);
    s_stop_sem = xSemaphoreCreateBinaryStatic(&s_stop_sem_storage);
    s_stop_done_sem = xSemaphoreCreateBinaryStatic(&s_stop_done_storage);
#ifdef HOST_RT_HOOKS
    { extern void host_note_stop_sem(SemaphoreHandle_t sem); host_note_stop_sem(s_stop_sem); }
#endif
    s_cap_tx_wake_sem = xSemaphoreCreateBinaryStatic(&s_cap_tx_wake_storage);
    s_cap_tx_serial_sem = xSemaphoreCreateMutexStatic(&s_cap_tx_serial_storage);
    s_cap_tx_active = 0;
    finder_stop_init(&s_stop_ctx);
    s_cap_session_id[0] = '\0';
    sim_cap_clear_locked();
    s_link_generation = 1;
    s_stop_active_flag = false;
#endif
    if (s_state_lock == NULL || s_req_lock == NULL || s_resp_sem == NULL ||
        s_pending_lock == NULL) {
        finder_health_mark_failed(FINDER_RES_USB_LINK);
        return ESP_ERR_NO_MEM;
    }
    if (s_tx_lock == NULL || s_seq_lock == NULL) {
        finder_health_mark_failed(FINDER_RES_USB_LINK);
        return ESP_ERR_NO_MEM;
    }
#if FINDER_SIM_STOP_ENABLED
    if (s_stop_lock == NULL || s_stop_sem == NULL || s_stop_done_sem == NULL) {
        finder_health_mark_failed(FINDER_RES_USB_LINK);
        return ESP_ERR_NO_MEM;
    }
#endif
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        nvs_flash_erase();
        err = nvs_flash_init();
    }
    if (err != ESP_OK) {
        finder_health_mark_failed(FINDER_RES_USB_LINK);
        return err;
    }
    load_identity();
    if (s_rx_encoded == NULL) {
        s_rx_encoded = heap_caps_malloc(RX_ENCODED_MAX, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    }
    if (s_rx_decoded == NULL) {
        s_rx_decoded = heap_caps_malloc(MAX_FRAME_BODY, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    }
    if (s_rx_text == NULL) {
#ifdef HOST_RT_HOOKS
        size_t host_cap = host_resp_cap_override ? host_resp_cap_override : (size_t)LINK_RESP_BODY_MAX;
        s_rx_text = heap_caps_calloc(1, host_cap + 4, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
#else
        s_rx_text = heap_caps_calloc(1, LINK_RESP_BODY_MAX, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
#endif
    }
    if (s_rx_encoded == NULL || s_rx_decoded == NULL || s_rx_text == NULL) {
        finder_health_note_alloc_failure();
        ESP_LOGE(TAG, "link RX buffer allocation failed");
        free(s_rx_encoded);
        free(s_rx_decoded);
        free(s_rx_text);
        s_rx_encoded = NULL;
        s_rx_decoded = NULL;
        s_rx_text = NULL;
        finder_health_mark_failed(FINDER_RES_USB_LINK);
        return ESP_ERR_NO_MEM;
    }
    usb_link_response_pool_init();
#if FINDER_SIM_STOP_ENABLED
    s_stop_task_handle = xTaskCreateStatic(usb_link_stop_task, "finder_stop",
                                           FINDER_STOP_TASK_STACK_BYTES, NULL, 7,
                                           s_stop_task_stack, &s_stop_task_tcb);
    if (s_stop_task_handle == NULL) {
        finder_health_mark_failed(FINDER_RES_USB_LINK);
        return ESP_ERR_NO_MEM;
    }
#endif
    BaseType_t ok = xTaskCreatePinnedToCore(link_task, "usb_link", 8192, NULL, 6, NULL, 0);
    if (ok != pdPASS) {
        finder_health_mark_failed(FINDER_RES_USB_LINK);
        return ESP_ERR_NO_MEM;
    }
    finder_health_set_ready(FINDER_RES_USB_LINK, true);
    return ESP_OK;
}

esp_err_t usb_link_pending_status(void)
{
    return s_pending_status;
}

esp_err_t usb_link_request(const char *method, const char *path,
                           const char *body_json, const char *preview_session,
                           bool force_full, link_response_t *out, int timeout_ms,
                           usb_link_perf_t *out_perf)
{
    if (out_perf != NULL) {
        memset(out_perf, 0, sizeof(*out_perf));
    }
    if (!s_has_secret || s_req_lock == NULL || s_resp_sem == NULL ||
        s_pending_lock == NULL) {
        return ESP_ERR_INVALID_STATE;
    }
    if (s_tx_lock == NULL || s_seq_lock == NULL) {
        return ESP_ERR_INVALID_STATE;
    }
    if (out == NULL || out->body == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    /* Phase 15R4A-1: a descriptor must carry the real capacity of its buffer
     * (bytes including the NUL).  An unbound descriptor (body_cap == 0) is
     * refused rather than giving the caller a fake 16384 illusion. */
    if (out->body_cap == 0) {
        return ESP_ERR_INVALID_ARG;
    }
#if FINDER_PERF_DIAG_ENABLED
    int64_t perf_lock_start_us = esp_timer_get_time();
    usb_link_perf_t perf;
    memset(&perf, 0, sizeof(perf));
#endif
    H_TAKE(s_req_lock, portMAX_DELAY);
#if FINDER_PERF_DIAG_ENABLED
    perf.lock_wait_us = perf_clamp_us(esp_timer_get_time() - perf_lock_start_us);
#endif
    esp_err_t result = ESP_ERR_TIMEOUT;
    uint16_t seq = alloc_seq();
    if (seq == 0) {
        H_GIVE(s_req_lock);
        return ESP_ERR_NO_MEM;
    }
#if FINDER_PERF_DIAG_ENABLED
    perf.seq = seq;
#endif
    /* Phase 12B: camera.list/select params include long exact device names
     * (bounded 128 bytes) plus an opaque device identity, so the request
     * envelope is larger than the old fixed preview/camera.get requests. */
    const size_t request_cap = 1536;
    char *request = malloc(request_cap);
    if (request == NULL) {
        finder_health_note_alloc_failure();
        H_GIVE(s_req_lock);
        return ESP_ERR_NO_MEM;
    }
    int offset = snprintf(request, request_cap,
                          "{\"device_id\":\"%s\",\"method\":\"%s\",\"path\":\"%s\",\"body\":%s,\"headers\":{",
                          s_device_id, method, path, body_json ? body_json : "null");
    if (offset < 0 || (size_t)offset >= request_cap) {
        free(request);
        H_GIVE(s_req_lock);
        return ESP_ERR_NO_MEM;
    }
    if (preview_session != NULL) {
        offset += snprintf(request + offset, request_cap - offset,
                           "\"X-Preview-Session\":\"%s\"", preview_session);
    }
    if (force_full) {
        offset += snprintf(request + offset, request_cap - offset,
                           "%s\"X-Preview-Force-Full\":\"1\"",
                           preview_session != NULL ? "," : "");
    }
    snprintf(request + offset, request_cap - offset, "}}");
    size_t json_len = strlen(request);
    size_t body_len = 1 + strlen(s_device_id) + json_len;
    uint8_t *body = malloc(body_len);
    if (body == NULL) {
        finder_health_note_alloc_failure();
        free(request);
        H_GIVE(s_req_lock);
        return ESP_ERR_NO_MEM;
    }
    body[0] = (uint8_t)strlen(s_device_id);
    memcpy(body + 1, s_device_id, strlen(s_device_id));
    memcpy(body + 1 + strlen(s_device_id), request, json_len);
    free(request);

    H_TAKE(s_pending_lock, portMAX_DELAY);
    H_TAKE(s_resp_sem, 0);
    (void)resp_clear(out);
    s_pending_seq = seq;
    s_pending_out = out;
    s_pending_done = false;
    s_pending_status = ESP_OK;
    s_pending_active = true;
#if FINDER_PERF_DIAG_ENABLED
    memset(&s_pending_perf, 0, sizeof(s_pending_perf));
    s_pending_perf.seq = seq;
    s_pending_sent_at_us = esp_timer_get_time();
    s_pending_first_pending = true;
    s_pending_complete_pending = true;
#endif
    H_GIVE(s_pending_lock);
#if FINDER_PERF_DIAG_ENABLED
    int64_t perf_send_start_us = esp_timer_get_time();
    perf.send_us = 0;
#endif
    finder_tx_result_t tx_result = send_frame(LINK_TYPE_REQ, seq, 0, body, body_len, true, false);
#if FINDER_PERF_DIAG_ENABLED
    perf.send_us = perf_clamp_us(esp_timer_get_time() - perf_send_start_us);
    perf.total_us = perf_clamp_us(esp_timer_get_time() - perf_lock_start_us);
    perf.valid = 1;
    perf.ok = 0;
#endif
    free(body);
    if (tx_result != FINDER_TX_OK) {
        /* Revoke receive-task write permission before returning so a late or
         * partial reply can never touch this caller's response buffer. */
        H_TAKE(s_pending_lock, portMAX_DELAY);
        (void)resp_clear(out);
        s_pending_active = false;
        s_pending_done = false;
        s_pending_out = NULL;
#if FINDER_PERF_DIAG_ENABLED
        perf.first_rx_us = 0;
        perf.rx_complete_us = 0;
        perf.cobs_us = 0;
        perf.crc_us = 0;
        perf.hmac_us = 0;
        perf_publish_locked(&perf);
#endif
        H_GIVE(s_pending_lock);
#if FINDER_PERF_DIAG_ENABLED
        if (out_perf != NULL) {
            *out_perf = perf;
        }
#endif
        H_GIVE(s_req_lock);
        switch (tx_result) {
        case FINDER_TX_ERR_NO_MEM:
            return ESP_ERR_NO_MEM;
        case FINDER_TX_ERR_AUTH:
            return ESP_ERR_INVALID_STATE;
        case FINDER_TX_ERR_ENCODE:
            return ESP_FAIL;
        default:
            return ESP_ERR_TIMEOUT;
        }
    }
#if defined(HOST_RT_HOOKS) && defined(HOST_REAL_RESP_WAIT)
    /* HOST_REAL_RESP_WAIT (15R4A-1, host-only): the firmware's own wait; the
     * host semaphore take reports a real wake (xSemaphoreGive) as pdTRUE and
     * a deadline wake by the scheduler as pdFALSE. */
    if (H_TAKE(s_resp_sem, pdMS_TO_TICKS(timeout_ms)) == pdTRUE) {
        result = ESP_OK;
    }
#elif defined(HOST_RT_HOOKS)
    /* Host-only reply-gate fixture: park at the reply wait until the harness
     * main thread releases it (GATEWAKE = reply queued, GATETIMEOUT = the
     * wait elapsed).  The call is made a second time with the gate's
     * one-shot release flag set, which is the firmware's own wait. */
    { extern int host_gate_resp_wait(SemaphoreHandle_t s, TickType_t ticks, int *timed_out);
      int gto = 0;
      int gwr = host_gate_resp_wait(s_resp_sem, pdMS_TO_TICKS(timeout_ms), &gto);
        if (gwr == 2) gwr = host_gate_resp_wait(s_resp_sem, pdMS_TO_TICKS(timeout_ms), &gto);
      if (gwr == 1) result = ESP_OK; }
#else
    if (H_TAKE(s_resp_sem, pdMS_TO_TICKS(timeout_ms)) == pdTRUE) {
        result = ESP_OK;
    }
#endif
    H_TAKE(s_pending_lock, portMAX_DELAY);
    if (result == ESP_OK) {
        /* Phase 15R4A-1: a reply that did not fit or was malformed resets
         * the descriptor and returns its local error, never ESP_OK. */
        result = s_pending_status;
    } else {
        /* Timeout: leave the caller's descriptor reset and empty. */
        (void)resp_clear(out);
    }
#if FINDER_PERF_DIAG_ENABLED
    perf.first_rx_us = s_pending_perf.first_rx_us;
    perf.rx_complete_us = s_pending_perf.rx_complete_us;
    perf.cobs_us = s_pending_perf.cobs_us;
    perf.crc_us = s_pending_perf.crc_us;
    perf.hmac_us = s_pending_perf.hmac_us;
    perf.total_us = perf_clamp_us(esp_timer_get_time() - perf_lock_start_us);
    perf.valid = 1;
    perf.ok = (result == ESP_OK) ? 1 : 0;
    perf_publish_locked(&perf);
#endif
    s_pending_active = false;
    s_pending_done = false;
    s_pending_out = NULL;
    H_GIVE(s_pending_lock);
#if FINDER_PERF_DIAG_ENABLED
    if (out_perf != NULL) {
        *out_perf = perf;
    }
#endif
    H_GIVE(s_req_lock);
    return result;
}
