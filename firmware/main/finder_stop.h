/* Phase 15B SIM-only Finder STOP state machine (pure C, host-testable).
 *
 * This module owns protocol-binding validation and terminal state rules.
 * It contains no ESP-IDF, FreeRTOS, allocation, USB or LVGL calls so the
 * same logic can be exercised by host C tests and by the firmware STOP
 * task/link/UI under CONFIG_TOUCHUI_FINDER_SIM_STOP.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define FINDER_STOP_ID_LEN        32
#define FINDER_STOP_ID_BUF        (FINDER_STOP_ID_LEN + 1)
#define FINDER_STOP_DEVICE_MAX    64
#define FINDER_STOP_DEVICE_BUF    (FINDER_STOP_DEVICE_MAX + 1)
#define FINDER_STOP_SESSION_MAX   64
#define FINDER_STOP_SESSION_BUF   (FINDER_STOP_SESSION_MAX + 1)
#define FINDER_STOP_REASON_MAX    40
#define FINDER_STOP_TOUCH_MAX     5
#define FINDER_STOP_TIMEOUT_MS    5000

typedef enum {
    FINDER_STOP_IDLE = 0,
    FINDER_STOP_REQUESTED,
    FINDER_STOP_ACCEPTED,
    FINDER_STOP_STOPPED,
    FINDER_STOP_UNCONFIRMED,
    FINDER_STOP_UNAVAILABLE,
} finder_stop_state_t;

typedef struct {
    bool active;
    finder_stop_state_t state;
    bool has_final;
    finder_stop_state_t final_state;
    uint32_t generation;
    char stop_id[FINDER_STOP_ID_BUF];
    char device_id[FINDER_STOP_DEVICE_BUF];
    char session_id[FINDER_STOP_SESSION_BUF];
    uint32_t link_generation;
    uint16_t seq;
    int64_t requested_ms;
    int64_t deadline_ms;
    int64_t accepted_ms;
    int64_t accept_ms;        /* Phase 15R3: monotonic commit time of the final result */
    bool expired_committed;   /* deadline policy already committed Unconfirmed */
    char reason[FINDER_STOP_REASON_MAX];
} finder_stop_ctx_t;

typedef struct {
    bool frame_is_resp;
    bool authenticated;
    uint16_t seq;
    int status;
    bool gateway_ok;
    bool has_result;
    bool has_accepted;
    bool accepted;
    bool has_stopped;
    bool stopped;
    bool has_link_generation;
    uint32_t link_generation;
    const char *stop_id;
    const char *device_id;
    const char *session_id;
    const char *state_text;
} finder_stop_response_t;

typedef enum {
    FINDER_STOP_RX_IGNORED = 0,
    FINDER_STOP_RX_ACCEPTED,
    FINDER_STOP_RX_UNAVAILABLE,
} finder_stop_rx_result_t;

/* Phase 15R1: the STOP touch state remembers whether the previous poll had
 * any contact and whether a contact was already latched on the STOP button.
 * A contact only triggers on its own fresh down inside the visible button;
 * a finger held across a reset (screen wake, page switch, capability change)
 * and a contact sliding in from outside only latch, they never trigger until
 * the finger lifts. */
typedef struct {
    int prev_count;
    int prev_inside;
    bool gesture_consumed;
    bool down_latched;
} finder_stop_touch_state_t;

/* Phase 15R1 shared STOP interaction judgement.  One atomic snapshot built
 * in update_ui is consumed by rendering, the raw touch machine, the preview
 * gesture admission and the status-bar long press, so visibility, hit-test,
 * occlusion and availability can never disagree.  Coordinates are fixed
 * screen pixels (never image-transform coordinates). */
#define FINDER_STOP_BLOCK_NONE    0u
#define FINDER_STOP_BLOCK_HIDDEN  1u   /* screen off / wake not released */
#define FINDER_STOP_BLOCK_NOT_READY 2u /* layout switching, control not built */
#define FINDER_STOP_BLOCK_OCCLUDED 4u  /* higher layer covers the button */
#define FINDER_STOP_BLOCK_UNCALIBRATED 8u

typedef enum {
    FINDER_STOP_VIS_HIDDEN = 0,   /* default build, black screen, not ready */
    FINDER_STOP_VIS_VISIBLE,      /* visible & usable (SIM ONLY, idle/result) */
    FINDER_STOP_VIS_UNAVAILABLE,  /* visible, SIM ONLY + short reason */
    FINDER_STOP_VIS_BUSY,         /* visible, request in flight */
} finder_stop_visibility_t;

typedef struct {
    bool screen_on;
    bool wake_settled;     /* wake swallow finished (finger lifted) */
    bool control_ready;    /* layout settled and all STOP objects built */
    bool occluded;         /* higher layer (cancelling modal) covers STOP */
    int x, y, w, h;        /* fixed screen-coordinate rectangle */
    bool available;        /* host simulation STOP capability usable */
    bool in_flight;        /* one request is already active */
    finder_stop_state_t state;
} finder_stop_interact_t;

typedef struct {
    finder_stop_visibility_t visibility;
    bool drawn;            /* the button object is shown on screen */
    bool hit_enabled;      /* raw contact inside rect acts on STOP */
    bool hit;              /* point (for hit_test) inside visible button */
    finder_stop_state_t shown_state;
    const char *label;
    bool busy;
} finder_stop_view_t;

typedef enum {
    FINDER_STOP_PRESS_IGNORED = 0,  /* zero contacts / no hit: no side effect */
    FINDER_STOP_PRESS_WAKE_ONLY,    /* black screen first touch: wake only */
    FINDER_STOP_PRESS_NOT_READY,    /* control not ready / occluded */
    FINDER_STOP_PRESS_UNAVAILABLE,  /* visible but no usable channel */
    FINDER_STOP_PRESS_ALREADY_ACTIVE, /* same in-flight request, merged */
    FINDER_STOP_PRESS_STARTED,      /* a new request was registered */
} finder_stop_press_result_t;

/* Production TX gate used by usb_link.c send_frame(): a priority STOP request
 * blocks new ordinary frame starts until the complete STOP frame has been
 * written and released.  Pure state only; the FreeRTOS mutex/queue remains in
 * usb_link.c. */
typedef struct {
    volatile bool stop_pending;
} finder_stop_tx_gate_t;

typedef struct {
    bool trigger;
    bool consume_gesture;
    int inside_count;
    int count;
} finder_stop_touch_result_t;

bool finder_stop_valid_id(const char *id);
void finder_stop_tx_gate_init(finder_stop_tx_gate_t *gate);
void finder_stop_tx_request_priority(finder_stop_tx_gate_t *gate);
bool finder_stop_tx_ordinary_allowed(const finder_stop_tx_gate_t *gate);
void finder_stop_tx_complete_priority(finder_stop_tx_gate_t *gate);
size_t finder_stop_format_request(char *out, size_t out_len,
                                  const char *device_id, const char *stop_id,
                                  const char *session_id,
                                  uint32_t link_generation);
size_t finder_stop_format_request_ex(char *out, size_t out_len,
                                     const char *device_id,
                                     const char *stop_id,
                                     const char *session_id,
                                     uint32_t link_generation,
                                     const char *finder_sim_request);
#define FINDER_SIM_CAPABILITY_VERSION 1
bool finder_stop_valid_token(const char *value, size_t max_len);
void finder_stop_format_id(char out[FINDER_STOP_ID_BUF], const uint8_t random[16]);

void finder_stop_init(finder_stop_ctx_t *ctx);
bool finder_stop_begin(finder_stop_ctx_t *ctx, const char *stop_id,
                       const char *device_id, const char *session_id,
                       uint32_t link_generation, uint16_t seq,
                       int64_t now_ms, int64_t timeout_ms);
bool finder_stop_is_active(const finder_stop_ctx_t *ctx);
const char *finder_stop_state_label(finder_stop_state_t state);

finder_stop_rx_result_t finder_stop_apply_response(finder_stop_ctx_t *ctx,
                                                   const finder_stop_response_t *rx,
                                                   int64_t now_ms);
bool finder_stop_promote(finder_stop_ctx_t *ctx);
bool finder_stop_timeout(finder_stop_ctx_t *ctx, int64_t now_ms);
bool finder_stop_link_lost(finder_stop_ctx_t *ctx, int64_t now_ms,
                           const char *reason);

void finder_stop_touch_reset(finder_stop_touch_state_t *state);
void finder_stop_touch_update(finder_stop_touch_state_t *state,
                              int count, const int *xs, const int *ys,
                              int rect_x, int rect_y, int rect_w, int rect_h,
                              finder_stop_touch_result_t *out);

bool finder_stop_rect_contains(int px, int py, int rx, int ry, int rw, int rh);
bool finder_stop_rects_overlap(int ax, int ay, int aw, int ah,
                               int bx, int by, int bw, int bh);
void finder_stop_view_eval(const finder_stop_interact_t *in,
                           finder_stop_view_t *out);
bool finder_stop_hit_test(const finder_stop_interact_t *in, int x, int y);
void finder_stop_touch_update_gated(finder_stop_touch_state_t *state,
                                    const finder_stop_interact_t *in,
                                    int count, const int *xs, const int *ys,
                                    finder_stop_touch_result_t *out);
finder_stop_press_result_t finder_stop_press_judge(unsigned int blockers,
                                                   int count);
const char *finder_stop_press_result_name(finder_stop_press_result_t r);
