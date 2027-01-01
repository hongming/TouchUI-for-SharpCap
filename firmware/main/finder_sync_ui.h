/* Phase 15E SIM-only explicit Solve & Sync UI/workflow state machine.
 *
 * Pure C (no ESP-IDF, LVGL, allocation, USB or driver calls) so the same
 * logic can be exercised by host C tests and by the firmware SIM-only UI
 * under CONFIG_TOUCHUI_FINDER_SIM_STOP.  Default builds do not compile this
 * module and have no Solve & Sync entry, command or modal.
 *
 * The host owns the main-axis coordinate, the one-time intent and the only
 * protected SyncTo submission path.  This module only formats the exact
 * narrow request parameter shapes and models the local UI flow, expiry,
 * new-touch confirmation, STOP invalidation and late-response isolation.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define FINDER_SYNC_ID_LEN          32
#define FINDER_SYNC_ID_BUF          (FINDER_SYNC_ID_LEN + 1)
#define FINDER_SYNC_SOLUTION_MAX    128
#define FINDER_SYNC_SOLUTION_BUF    (FINDER_SYNC_SOLUTION_MAX + 1)
#define FINDER_SYNC_TEXT_MAX        128
#define FINDER_SYNC_REASON_MAX      48
#define FINDER_SYNC_MOUNT_MAX       64
#define FINDER_SYNC_PROFILE_MAX     64
#define FINDER_SYNC_EPOCH_MAX       24
#define FINDER_SYNC_CONFIRM_TTL_MAX_MS 15000

/* Fixed SIM-only touch geometry (720x720).  The confirmation button is
 * spatially separated from the SIM STOP block (screen rectangle
 * x=[510,690), y=[2,82), see FINDER_STOP_BTN_X/Y/W/H in finder_config.h)
 * and from the original Solve dock button.  Confirm modal buttons keep
 * their original panel positions (the panel sits at y=84 below the STOP
 * block; see main.c). */
#define FINDER_SYNC_ENTRY_X      8
#define FINDER_SYNC_ENTRY_Y      518
#define FINDER_SYNC_ENTRY_W      176
#define FINDER_SYNC_ENTRY_H      58
#define FINDER_SYNC_PANEL_X      24
#define FINDER_SYNC_PANEL_Y      84
#define FINDER_SYNC_PANEL_W      488
#define FINDER_SYNC_PANEL_H      466
#define FINDER_SYNC_CONFIRM_X    48
#define FINDER_SYNC_CONFIRM_Y    468
#define FINDER_SYNC_CONFIRM_W    184
#define FINDER_SYNC_CONFIRM_H    60
#define FINDER_SYNC_CANCEL_X     256
#define FINDER_SYNC_CANCEL_Y     468
#define FINDER_SYNC_CANCEL_W     156
#define FINDER_SYNC_CANCEL_H     60

#define FINDER_SYNC_LABEL_TEXT          "Main scope center \xC2\xB7 J2000"
#define FINDER_SYNC_ACCEPTED_TEXT       "Sync accepted \xC2\xB7 Solve again"
#define FINDER_SYNC_UNCONFIRMED_TEXT    "Sync unconfirmed \xC2\xB7 Check mount"
#define FINDER_SYNC_UNAVAILABLE_TEXT    "Sync unavailable \xE2\x80\x94 no trusted WCS"
#define FINDER_SYNC_WILL_UPDATE_TEXT    "Mount pointing coordinates will be updated"
#define FINDER_SYNC_EXPIRED_TEXT        "Sync confirmation expired"
#define FINDER_SYNC_CANCELLED_TEXT      "Sync confirmation cancelled"
#define FINDER_SYNC_UNCALIBRATED_TEXT   "Calibrate electronic coaxial alignment first"
#define FINDER_SYNC_TRACKING_REQUIRED_TEXT \
    "\xE8\xAF\xB7\xE5\x85\x88\xE5\x9C\xA8\xE4\xB8\xBB\xE6\x9C\xBA\xE7\xA1\xAE\xE8\xAE\xA4\xE8\xB7\x9F\xE8\xB8\xAA"

typedef enum {
    FINDER_SYNC_STATE_IDLE = 0,
    FINDER_SYNC_STATE_PANEL,
    FINDER_SYNC_STATE_SOLVING,
    FINDER_SYNC_STATE_PREPARING,
    FINDER_SYNC_STATE_CONFIRMING,
    FINDER_SYNC_STATE_CONFIRM_PENDING,
    FINDER_SYNC_STATE_ACCEPTED,
    FINDER_SYNC_STATE_UNCONFIRMED,
    FINDER_SYNC_STATE_REJECTED,
    FINDER_SYNC_STATE_EXPIRED,
    FINDER_SYNC_STATE_CANCELLED,
} finder_sync_state_t;

typedef struct {
    finder_sync_state_t state;
    uint32_t generation;
    bool calibrated;
    bool confirm_armed;
    bool stop_after_confirm;
    bool has_camera_offset;
    bool has_mount_separation;
    double ra_hours;
    double dec_deg;
    double camera_center_offset_deg;
    double mount_separation_deg;
    double solve_age_seconds;
    double solve_expires_seconds;
    double confirm_ttl_seconds;
    int64_t expires_ms;
    int64_t updated_ms;
    char operation_id[FINDER_SYNC_ID_BUF];
    char solution_id[FINDER_SYNC_SOLUTION_BUF];
    char job_id[FINDER_SYNC_SOLUTION_BUF];
    char intent_id[FINDER_SYNC_ID_BUF];
    char mount_name[FINDER_SYNC_MOUNT_MAX];
    char mount_epoch[FINDER_SYNC_EPOCH_MAX];
    char profile_id[FINDER_SYNC_PROFILE_MAX];
    char profile_name[FINDER_SYNC_PROFILE_MAX];
    char message[FINDER_SYNC_TEXT_MAX];
    char reason[FINDER_SYNC_REASON_MAX];
} finder_sync_ctx_t;

void finder_sync_init(finder_sync_ctx_t *ctx);
const char *finder_sync_state_name(finder_sync_state_t state);

bool finder_sync_valid_hex_id(const char *value);
bool finder_sync_valid_solution_id(const char *value);
void finder_sync_format_hex_id(char out[FINDER_SYNC_ID_BUF], const uint8_t random[16]);

size_t finder_sync_format_prepare_params(char *out, size_t out_len,
                                         const char *solution_id,
                                         const char *operation_id);
size_t finder_sync_format_confirm_params(char *out, size_t out_len,
                                         const char *intent_id,
                                         const char *operation_id);
size_t finder_sync_format_cancel_params(char *out, size_t out_len,
                                        const char *intent_id,
                                        const char *operation_id);
size_t finder_sync_format_status_params(char *out, size_t out_len,
                                        const char *operation_id);

/* Entry panel; calibrated=false shows the calibration prompt and refuses
 * starting a solve.  Opening always invalidates any earlier flow. */
void finder_sync_open_panel(finder_sync_ctx_t *ctx, bool calibrated,
                            const char *mount_name, const char *profile_name,
                            int64_t now_ms);
bool finder_sync_can_start(const finder_sync_ctx_t *ctx);

/* Explicit start of one solve-only flow.  Caller must then call the existing
 * annotation solve start and report the returned job id with note_job. */
bool finder_sync_begin_solve(finder_sync_ctx_t *ctx, const char *operation_id,
                             int64_t now_ms, uint32_t *out_generation);
void finder_sync_note_job(finder_sync_ctx_t *ctx, uint32_t generation,
                          const char *job_id);

/* A new solve finished.  Only a fresh success whose solution_id equals the
 * job recorded for THIS flow transitions to PREPARING and returns true. */
bool finder_sync_solve_finished(finder_sync_ctx_t *ctx, uint32_t generation,
                                bool success, bool fresh,
                                const char *solution_id, int64_t now_ms,
                                uint32_t *out_prepare_generation);
bool finder_sync_prepare_allowed(const finder_sync_ctx_t *ctx,
                                 uint32_t generation);

/* Host prepare response.  Late/mismatched responses are ignored. */
bool finder_sync_on_prepare_result(
    finder_sync_ctx_t *ctx, uint32_t generation, bool ok,
    const char *intent_id, const char *solution_id,
    double ra_hours, double dec_deg,
    const char *profile_name, const char *mount_name, const char *mount_epoch,
    double solve_age_seconds, double expires_in_ms,
    double camera_offset_deg, bool has_camera_offset,
    double mount_separation_deg, bool has_mount_separation,
    const char *message, const char *reason, int64_t now_ms);

void finder_sync_tick(finder_sync_ctx_t *ctx, int64_t now_ms);
bool finder_sync_confirm_press(finder_sync_ctx_t *ctx, uint32_t generation,
                               int x, int y, int64_t now_ms);
bool finder_sync_confirm_release(finder_sync_ctx_t *ctx, uint32_t generation,
                                 int x, int y, int touch_count, int64_t now_ms);
void finder_sync_confirm_disarm(finder_sync_ctx_t *ctx);
bool finder_sync_cancel(finder_sync_ctx_t *ctx, uint32_t generation,
                        int64_t now_ms);

/* Host confirm response.  Only the single in-flight confirm may settle it. */
bool finder_sync_on_confirm_result(finder_sync_ctx_t *ctx, uint32_t generation,
                                   bool ok, bool accepted, bool unconfirmed,
                                   const char *message, const char *reason,
                                   int64_t now_ms);

/* STOP invalidates every unsubmitted UI flow; an already-sent confirm keeps
 * its own result (never reported as revoked/compensated). */
void finder_sync_on_stop(finder_sync_ctx_t *ctx, int64_t now_ms);
void finder_sync_on_link_lost(finder_sync_ctx_t *ctx);
void finder_sync_on_external_change(finder_sync_ctx_t *ctx, const char *reason);
void finder_sync_dismiss(finder_sync_ctx_t *ctx);

bool finder_sync_confirm_visible(const finder_sync_ctx_t *ctx);
bool finder_sync_any_modal_visible(const finder_sync_ctx_t *ctx);
bool finder_sync_in_progress(const finder_sync_ctx_t *ctx);
bool finder_sync_confirm_rect_contains(int x, int y);
bool finder_sync_entry_rect_contains(int x, int y);
