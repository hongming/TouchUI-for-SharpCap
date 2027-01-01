/* TouchUI USB link protocol (matches bridge/usb_link.py).
 *
 * Framed COBS + CRC32 + HMAC-SHA256 over the ESP32-P4 native USB CDC-ACM
 * port.  The device stores only its own id and a revocable per-device secret
 * issued by the TouchUI relay after operator confirmation.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"
#include "finder_stop.h"

#define LINK_TYPE_REQ    0x01
#define LINK_TYPE_RESP   0x02
#define LINK_TYPE_BIN    0x03
#define LINK_TYPE_EVENT  0x04
#define LINK_TYPE_HELLO  0x05

#define LINK_FLAG_AUTH   0x01

/* Bounded text response buffer.  14R6-C bench found a fresh-solve
 * sky.annotation.targets response of 10,291 bytes (23 targets + validity /
 * binding / calibration metadata), exceeding the old 8 KiB cap and making
 * the firmware drop the frame ("frame too large") so Overlay showed
 * "request failed".  16 KiB covers the bounded 32-target protocol maximum
 * while remaining a fixed PSRAM allocation (no internal-heap growth). */
#define LINK_RESP_BODY_MAX 16384
#define LINK_RESPONSE_SLOTS 17

typedef enum {
    LINK_STATE_STARTING = 0,
    LINK_STATE_UNPAIRED,   /* waiting for TouchUI confirmation, code shown */
    LINK_STATE_PAIRED,     /* secret stored; requests allowed */
    LINK_STATE_REVOKED,    /* pairing was revoked by TouchUI */
} link_state_t;

/* Phase 15R4A-1: a response descriptor carries the real capacity (in bytes,
 * including the terminating NUL) of the buffer it points at.  The capacity is
 * set only by usb_link_response_bind() / usb_link_request() from the pool
 * geometry; it is never inferred from the pointer and a small buffer is
 * never told it holds LINK_RESP_BODY_MAX.  A descriptor with body_cap == 0
 * is unbound and refused by usb_link_request(). */
typedef struct {
    int status;                 /* HTTP-like status from the relay */
    char *body;                 /* preallocated PSRAM buffer (NUL-terminated) */
    size_t body_cap;            /* usable bytes of body, including the NUL */
} link_response_t;

/* Opt-in performance timestamps (microseconds, monotonic).  Zero when
 * CONFIG_TOUCHUI_FINDER_PERF_DIAG is disabled; no image data or secrets. */
typedef struct {
    int32_t lock_wait_us;      /* waiting for the single USB request lock */
    int32_t send_us;           /* request COBS/HMAC framing + CDC write/flush */
    int32_t first_rx_us;       /* request send start -> first response byte */
    int32_t rx_complete_us;    /* request send start -> response delimiter */
    int32_t cobs_us;           /* inbound COBS decoding for this response */
    int32_t crc_us;            /* inbound CRC32 check for this response */
    int32_t hmac_us;           /* inbound HMAC-SHA256 check for this response */
    int32_t total_us;          /* request entry -> response/timeout cleanup */
    uint16_t seq;              /* non-secret request sequence on the wire */
    uint8_t valid;             /* 1 = this snapshot belongs to seq */
    uint8_t ok;                /* 1 = matching response completed (ESP_OK) */
} usb_link_perf_t;

/* Phase 14R6-D (R08): one entry of the bounded per-request timing history.
 * Published under s_pending_lock while s_req_lock is still held; keyed by the
 * non-secret wire sequence number.  Zero fields in the default build. */
#define USB_LINK_PERF_HISTORY 8
typedef struct {
    uint16_t seq;
    uint8_t ok;
    int32_t lock_wait_us;
    int32_t send_us;
    int32_t first_rx_us;
    int32_t rx_complete_us;
    int32_t cobs_us;
    int32_t crc_us;
    int32_t hmac_us;
    int32_t total_us;
} usb_link_perf_history_entry_t;

typedef void (*link_state_cb_t)(void);
/* Called from the link task for each authenticated BIN frame (preview JPEG).
 * The data pointer is only valid during the callback. */
typedef void (*link_bin_cb_t)(const char *meta_json, const uint8_t *data, size_t len);

esp_err_t usb_link_start(void);

/* Phase 14R1: all 17 request response buffers are preallocated once in PSRAM
 * (no per-request response allocation).  Callers still own distinct slots; a
 * failed slot returns NULL and callers must fail safely without dereferencing.
 * usb_link_response_pool_init() returns the number of failed slots (0 = ok). */
int usb_link_response_pool_init(void);
char *usb_link_response_buffer(int slot);
int usb_link_response_pool_failed(void);
/* Phase 15R4A-1: real capacity in bytes (including the terminating NUL) of
 * the response buffer bound to a pool slot; 0 for an invalid or failed slot. */
size_t usb_link_response_capacity(int slot);
/* Phase 15R4A-1: bind a response descriptor to a pool slot.  The capacity is
 * the slot's real buffer size (including the NUL) and status is reset; the
 * body is emptied.  Returns false (and leaves *out zeroed/unbound, status 0,
 * no body write) when out is NULL or the slot has no buffer.  Always rebinds
 * the whole descriptor; callers must follow the return value. */
bool usb_link_response_bind(link_response_t *out, int slot);
/* Phase 15R4A-1 outcome of usb_link_request() (usb_link_pending_status()):
 *   ESP_OK                reply received and stored (out->status >= 0)
 *   ESP_ERR_INVALID_SIZE  RESP body or BIN metadata does not fit
 *                         out->body_cap; or BIN metadata absent/truncated.
 *                         out was reset (status -1, empty body).
 *   ESP_ERR_NOT_FINISHED  RESP arrived but could not be parsed/completed
 *                         (out reset: status -1, empty body).
 *   ESP_ERR_INVALID_ARG   bad descriptor (NULL body or body_cap == 0)
 *   ESP_ERR_INVALID_STATE no secret / locks not ready
 *   ESP_ERR_TIMEOUT       no reply within timeout_ms (out reset, empty)
 *   ESP_ERR_NO_MEM        request allocation or sequence exhausted
 * usb_link_request() itself keeps its previous return values: ESP_OK when a
 * reply arrived before timeout_ms, otherwise the I/O error.  When it returns
 * ESP_OK the waiter reads usb_link_pending_status() for the outcome above. */
esp_err_t usb_link_pending_status(void);

link_state_t usb_link_state(void);
const char *usb_link_pair_code(void);
bool usb_link_has_secret(void);
/* Monotonic milliseconds of the last CRC-valid USB payload (any type). */
int64_t usb_link_last_rx_ms(void);
/* Monotonic milliseconds of the last RESP/BIN frame accepted by the host
 * (any HTTP-like status except 401); 0 if none yet.  Phase 11 diagnostics. */
int64_t usb_link_last_ok_rx_ms(void);
/* Monotonic milliseconds of the last RESP frame carrying status 401; 0 none. */
int64_t usb_link_last_auth_error_ms(void);

/* Synchronous allowlisted Gateway request.  Returns ESP_OK when a RESP
 * frame arrived before timeout_ms; HTTP status is in out->status.
 * Phase 14R3 (R08): out_perf (optional) receives the timing snapshot for
 * THIS request, copied while s_req_lock is still held, so another task can
 * never overwrite it.  Snapshot fields are zero when perf diag is disabled. */
esp_err_t usb_link_request(const char *method, const char *path,
                           const char *body_json, const char *preview_session,
                           bool force_full, link_response_t *out, int timeout_ms,
                           usb_link_perf_t *out_perf);

/* Phase 15B SIM-only Finder STOP path.  All functions are safe no-ops/false
 * in the default build (FINDER_SIM_STOP_ENABLED == 0).  usb_link_stop_press
 * only queues a short non-blocking request for the STOP task; it never waits
 * for USB, HTTP or the driver in an LVGL callback. */
typedef struct {
    finder_stop_state_t state;
    bool active;
    uint32_t generation;
} usb_link_stop_status_t;

/* Phase 15R2: explicit, authenticated simulation capability bound to the
 * current connection (only in SIM builds; default build reports false). */
typedef struct {
    bool stop;
    bool sync;
    uint32_t link_generation;
} usb_link_sim_capability_t;

bool usb_link_stop_press(void);
finder_stop_press_result_t usb_link_stop_last_result(void);
bool usb_link_stop_active(void);
bool usb_link_stop_available(void);
bool usb_link_sync_available(void);
bool usb_link_sim_capability(usb_link_sim_capability_t *out);
uint32_t usb_link_link_generation(void);
void usb_link_stop_status(usb_link_stop_status_t *out);
/* Phase 15R3: promote a committed in-flight result only for the exact
 * operation generation the UI refresh actually observed (0 = none). */
void usb_link_stop_ui_observed(uint32_t generation);

void usb_link_set_state_cb(link_state_cb_t cb);
/* Latest completed request timing snapshot (legacy diagnostic mirror;
 * callers that need their own request use the out_perf parameter). */
void usb_link_perf_snapshot(usb_link_perf_t *out);
/* Copy up to max_entries of the bounded per-request history (oldest ->
 * newest).  Returns the number of entries written; out == NULL only queries
 * last_seq.  last_seq (optional) always receives the newest valid seq. */
size_t usb_link_perf_history_snapshot(usb_link_perf_history_entry_t *out,
                                      size_t max_entries,
                                      uint16_t *last_seq);
void usb_link_set_bin_cb(link_bin_cb_t cb);
