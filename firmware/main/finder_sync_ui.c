/* Phase 15E SIM-only explicit Solve & Sync UI/workflow state machine. */
#include "finder_sync_ui.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

static void copy_text(char *dst, size_t dst_len, const char *src)
{
    if (dst == NULL || dst_len == 0) {
        return;
    }
    if (src == NULL) {
        dst[0] = '\0';
        return;
    }
    snprintf(dst, dst_len, "%s", src);
}

static bool finite_range(double value, double low, double high)
{
    return isfinite(value) && value >= low && value <= high;
}

const char *finder_sync_state_name(finder_sync_state_t state)
{
    switch (state) {
    case FINDER_SYNC_STATE_IDLE: return "idle";
    case FINDER_SYNC_STATE_PANEL: return "panel";
    case FINDER_SYNC_STATE_SOLVING: return "solving";
    case FINDER_SYNC_STATE_PREPARING: return "preparing";
    case FINDER_SYNC_STATE_CONFIRMING: return "confirming";
    case FINDER_SYNC_STATE_CONFIRM_PENDING: return "confirm_pending";
    case FINDER_SYNC_STATE_ACCEPTED: return "accepted";
    case FINDER_SYNC_STATE_UNCONFIRMED: return "unconfirmed";
    case FINDER_SYNC_STATE_REJECTED: return "rejected";
    case FINDER_SYNC_STATE_EXPIRED: return "expired";
    case FINDER_SYNC_STATE_CANCELLED: return "cancelled";
    default: return "unknown";
    }
}

void finder_sync_init(finder_sync_ctx_t *ctx)
{
    if (ctx == NULL) {
        return;
    }
    memset(ctx, 0, sizeof(*ctx));
    ctx->state = FINDER_SYNC_STATE_IDLE;
}

bool finder_sync_valid_hex_id(const char *value)
{
    if (value == NULL || strlen(value) != FINDER_SYNC_ID_LEN) {
        return false;
    }
    for (size_t i = 0; i < FINDER_SYNC_ID_LEN; i++) {
        char c = value[i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) {
            return false;
        }
    }
    return true;
}

bool finder_sync_valid_solution_id(const char *value)
{
    if (value == NULL) {
        return false;
    }
    size_t len = strlen(value);
    if (len < 1 || len > FINDER_SYNC_SOLUTION_MAX) {
        return false;
    }
    char first = value[0];
    if (!((first >= 'A' && first <= 'Z') || (first >= 'a' && first <= 'z') ||
          (first >= '0' && first <= '9'))) {
        return false;
    }
    for (size_t i = 1; i < len; i++) {
        char c = value[i];
        if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
              (c >= '0' && c <= '9') || c == '.' || c == '_' || c == ':' ||
              c == '-')) {
            return false;
        }
    }
    return true;
}

void finder_sync_format_hex_id(char out[FINDER_SYNC_ID_BUF],
                               const uint8_t random[16])
{
    static const char hex[] = "0123456789abcdef";
    if (out == NULL) {
        return;
    }
    if (random == NULL) {
        out[0] = '\0';
        return;
    }
    for (size_t i = 0; i < 16; i++) {
        out[i * 2] = hex[(random[i] >> 4) & 0x0F];
        out[i * 2 + 1] = hex[random[i] & 0x0F];
    }
    out[FINDER_SYNC_ID_LEN] = '\0';
}

static size_t format_params(char *out, size_t out_len, const char *first_key,
                            const char *first_value, const char *second_key,
                            const char *second_value)
{
    if (out == NULL || out_len == 0) {
        return 0;
    }
    int written = snprintf(out, out_len, "{\"%s\":\"%s\",\"%s\":\"%s\"}",
                           first_key, first_value, second_key, second_value);
    if (written <= 0 || (size_t)written >= out_len) {
        out[0] = '\0';
        return 0;
    }
    return (size_t)written;
}

size_t finder_sync_format_prepare_params(char *out, size_t out_len,
                                         const char *solution_id,
                                         const char *operation_id)
{
    if (!finder_sync_valid_solution_id(solution_id) ||
        !finder_sync_valid_hex_id(operation_id)) {
        if (out != NULL && out_len > 0) {
            out[0] = '\0';
        }
        return 0;
    }
    return format_params(out, out_len, "solution_id", solution_id,
                         "operation_id", operation_id);
}

size_t finder_sync_format_confirm_params(char *out, size_t out_len,
                                         const char *intent_id,
                                         const char *operation_id)
{
    if (!finder_sync_valid_hex_id(intent_id) ||
        !finder_sync_valid_hex_id(operation_id)) {
        if (out != NULL && out_len > 0) {
            out[0] = '\0';
        }
        return 0;
    }
    return format_params(out, out_len, "intent_id", intent_id,
                         "operation_id", operation_id);
}

size_t finder_sync_format_cancel_params(char *out, size_t out_len,
                                        const char *intent_id,
                                        const char *operation_id)
{
    if (!finder_sync_valid_hex_id(intent_id) ||
        !finder_sync_valid_hex_id(operation_id)) {
        if (out != NULL && out_len > 0) {
            out[0] = '\0';
        }
        return 0;
    }
    return format_params(out, out_len, "intent_id", intent_id,
                         "operation_id", operation_id);
}

size_t finder_sync_format_status_params(char *out, size_t out_len,
                                        const char *operation_id)
{
    if (out == NULL || out_len == 0) {
        return 0;
    }
    if (!finder_sync_valid_hex_id(operation_id)) {
        out[0] = '\0';
        return 0;
    }
    int written = snprintf(out, out_len, "{\"operation_id\":\"%s\"}",
                           operation_id);
    if (written <= 0 || (size_t)written >= out_len) {
        out[0] = '\0';
        return 0;
    }
    return (size_t)written;
}

bool finder_sync_confirm_rect_contains(int x, int y)
{
    return x >= FINDER_SYNC_CONFIRM_X &&
           x < FINDER_SYNC_CONFIRM_X + FINDER_SYNC_CONFIRM_W &&
           y >= FINDER_SYNC_CONFIRM_Y &&
           y < FINDER_SYNC_CONFIRM_Y + FINDER_SYNC_CONFIRM_H;
}

bool finder_sync_entry_rect_contains(int x, int y)
{
    return x >= FINDER_SYNC_ENTRY_X &&
           x < FINDER_SYNC_ENTRY_X + FINDER_SYNC_ENTRY_W &&
           y >= FINDER_SYNC_ENTRY_Y &&
           y < FINDER_SYNC_ENTRY_Y + FINDER_SYNC_ENTRY_H;
}

static void clear_flow_locked(finder_sync_ctx_t *ctx, finder_sync_state_t state,
                              int64_t now_ms, const char *reason,
                              const char *message)
{
    ctx->generation++;
    if (ctx->generation == 0) {
        ctx->generation = 1;
    }
    ctx->state = state;
    ctx->confirm_armed = false;
    ctx->stop_after_confirm = false;
    ctx->intent_id[0] = '\0';
    ctx->updated_ms = now_ms;
    copy_text(ctx->reason, sizeof(ctx->reason), reason);
    copy_text(ctx->message, sizeof(ctx->message), message);
}

void finder_sync_open_panel(finder_sync_ctx_t *ctx, bool calibrated,
                            const char *mount_name, const char *profile_name,
                            int64_t now_ms)
{
    if (ctx == NULL) {
        return;
    }
    clear_flow_locked(ctx, FINDER_SYNC_STATE_PANEL, now_ms, NULL, NULL);
    ctx->calibrated = calibrated;
    ctx->solution_id[0] = '\0';
    ctx->job_id[0] = '\0';
    ctx->intent_id[0] = '\0';
    ctx->ra_hours = 0.0;
    ctx->dec_deg = 0.0;
    ctx->camera_center_offset_deg = 0.0;
    ctx->mount_separation_deg = 0.0;
    ctx->has_camera_offset = false;
    ctx->has_mount_separation = false;
    ctx->expires_ms = 0;
    copy_text(ctx->mount_name, sizeof(ctx->mount_name), mount_name);
    copy_text(ctx->profile_name, sizeof(ctx->profile_name), profile_name);
    if (!calibrated) {
        copy_text(ctx->message, sizeof(ctx->message),
                  FINDER_SYNC_UNCALIBRATED_TEXT);
    }
}

bool finder_sync_can_start(const finder_sync_ctx_t *ctx)
{
    return ctx != NULL && ctx->state == FINDER_SYNC_STATE_PANEL &&
           ctx->calibrated;
}

bool finder_sync_begin_solve(finder_sync_ctx_t *ctx, const char *operation_id,
                             int64_t now_ms, uint32_t *out_generation)
{
    if (out_generation != NULL) {
        *out_generation = 0;
    }
    if (ctx == NULL || ctx->state != FINDER_SYNC_STATE_PANEL ||
        !ctx->calibrated || !finder_sync_valid_hex_id(operation_id)) {
        return false;
    }
    ctx->generation++;
    if (ctx->generation == 0) {
        ctx->generation = 1;
    }
    ctx->state = FINDER_SYNC_STATE_SOLVING;
    ctx->confirm_armed = false;
    ctx->stop_after_confirm = false;
    ctx->updated_ms = now_ms;
    copy_text(ctx->operation_id, sizeof(ctx->operation_id), operation_id);
    ctx->solution_id[0] = '\0';
    ctx->job_id[0] = '\0';
    ctx->intent_id[0] = '\0';
    ctx->reason[0] = '\0';
    copy_text(ctx->message, sizeof(ctx->message), "Solving...");
    if (out_generation != NULL) {
        *out_generation = ctx->generation;
    }
    return true;
}

void finder_sync_note_job(finder_sync_ctx_t *ctx, uint32_t generation,
                          const char *job_id)
{
    if (ctx == NULL || ctx->state != FINDER_SYNC_STATE_SOLVING ||
        ctx->generation != generation || !finder_sync_valid_solution_id(job_id)) {
        return;
    }
    copy_text(ctx->job_id, sizeof(ctx->job_id), job_id);
}

bool finder_sync_solve_finished(finder_sync_ctx_t *ctx, uint32_t generation,
                                bool success, bool fresh,
                                const char *solution_id, int64_t now_ms,
                                uint32_t *out_prepare_generation)
{
    if (out_prepare_generation != NULL) {
        *out_prepare_generation = 0;
    }
    if (ctx == NULL || ctx->state != FINDER_SYNC_STATE_SOLVING ||
        ctx->generation != generation) {
        return false;   /* STOP/cancel/link loss already invalidated flow */
    }
    if (!success || !fresh || !finder_sync_valid_solution_id(solution_id)) {
        clear_flow_locked(ctx, FINDER_SYNC_STATE_REJECTED, now_ms,
                          "solve_not_fresh", FINDER_SYNC_UNAVAILABLE_TEXT);
        return false;
    }
    if (ctx->job_id[0] == '\0' || strcmp(ctx->job_id, solution_id) != 0) {
        /* Never reuse an earlier/cached solve; require this flow's job. */
        clear_flow_locked(ctx, FINDER_SYNC_STATE_REJECTED, now_ms,
                          "solve_not_current", FINDER_SYNC_UNAVAILABLE_TEXT);
        return false;
    }
    ctx->generation++;
    if (ctx->generation == 0) {
        ctx->generation = 1;
    }
    copy_text(ctx->solution_id, sizeof(ctx->solution_id), solution_id);
    ctx->state = FINDER_SYNC_STATE_PREPARING;
    ctx->confirm_armed = false;
    ctx->updated_ms = now_ms;
    ctx->reason[0] = '\0';
    copy_text(ctx->message, sizeof(ctx->message), "Checking main scope center...");
    if (out_prepare_generation != NULL) {
        *out_prepare_generation = ctx->generation;
    }
    return true;
}

bool finder_sync_prepare_allowed(const finder_sync_ctx_t *ctx,
                                 uint32_t generation)
{
    return ctx != NULL && ctx->state == FINDER_SYNC_STATE_PREPARING &&
           ctx->generation == generation;
}

bool finder_sync_on_prepare_result(
    finder_sync_ctx_t *ctx, uint32_t generation, bool ok,
    const char *intent_id, const char *solution_id,
    double ra_hours, double dec_deg,
    const char *profile_name, const char *mount_name, const char *mount_epoch,
    double solve_age_seconds, double expires_in_ms,
    double camera_offset_deg, bool has_camera_offset,
    double mount_separation_deg, bool has_mount_separation,
    const char *message, const char *reason, int64_t now_ms)
{
    if (ctx == NULL || ctx->state != FINDER_SYNC_STATE_PREPARING ||
        ctx->generation != generation) {
        return false;
    }
    if (!ok || !finder_sync_valid_hex_id(intent_id) ||
        !finder_sync_valid_solution_id(solution_id) ||
        strcmp(solution_id, ctx->solution_id) != 0 ||
        !finite_range(ra_hours, 0.0, 24.0) ||
        !finite_range(dec_deg, -90.0, 90.0) ||
        !isfinite(expires_in_ms) || expires_in_ms <= 0.0) {
        clear_flow_locked(ctx, FINDER_SYNC_STATE_REJECTED, now_ms,
                          reason != NULL && reason[0] != '\0' ? reason : "sync_unavailable",
                          message != NULL && message[0] != '\0' ? message
                              : FINDER_SYNC_UNAVAILABLE_TEXT);
        (void)ra_hours;
        return false;
    }
    double ttl_ms = expires_in_ms;
    if (ttl_ms > (double)FINDER_SYNC_CONFIRM_TTL_MAX_MS) {
        ttl_ms = (double)FINDER_SYNC_CONFIRM_TTL_MAX_MS;
    }
    copy_text(ctx->intent_id, sizeof(ctx->intent_id), intent_id);
    ctx->ra_hours = ra_hours;
    ctx->dec_deg = dec_deg;
    ctx->has_camera_offset = has_camera_offset && isfinite(camera_offset_deg);
    if (ctx->has_camera_offset) {
        ctx->camera_center_offset_deg = camera_offset_deg;
    }
    ctx->has_mount_separation =
        has_mount_separation && isfinite(mount_separation_deg);
    if (ctx->has_mount_separation) {
        ctx->mount_separation_deg = mount_separation_deg;
    }
    if (isfinite(solve_age_seconds)) {
        ctx->solve_age_seconds = solve_age_seconds;
    }
    ctx->confirm_ttl_seconds = ttl_ms / 1000.0;
    ctx->expires_ms = now_ms + (int64_t)ttl_ms;
    ctx->updated_ms = now_ms;
    if (profile_name != NULL && profile_name[0] != '\0') {
        copy_text(ctx->profile_name, sizeof(ctx->profile_name), profile_name);
    }
    if (mount_name != NULL && mount_name[0] != '\0') {
        copy_text(ctx->mount_name, sizeof(ctx->mount_name), mount_name);
    }
    copy_text(ctx->mount_epoch, sizeof(ctx->mount_epoch),
              mount_epoch != NULL ? mount_epoch : "J2000");
    ctx->state = FINDER_SYNC_STATE_CONFIRMING;
    ctx->confirm_armed = false;
    ctx->stop_after_confirm = false;
    ctx->reason[0] = '\0';
    copy_text(ctx->message, sizeof(ctx->message), "Confirm Sync");
    return true;
}

void finder_sync_tick(finder_sync_ctx_t *ctx, int64_t now_ms)
{
    if (ctx == NULL || ctx->state != FINDER_SYNC_STATE_CONFIRMING) {
        return;
    }
    if (ctx->expires_ms > 0 && now_ms >= ctx->expires_ms) {
        clear_flow_locked(ctx, FINDER_SYNC_STATE_EXPIRED, now_ms,
                          "confirmation_expired", FINDER_SYNC_EXPIRED_TEXT);
    }
}

bool finder_sync_confirm_press(finder_sync_ctx_t *ctx, uint32_t generation,
                               int x, int y, int64_t now_ms)
{
    if (ctx == NULL) {
        return false;
    }
    if (ctx->state != FINDER_SYNC_STATE_CONFIRMING ||
        ctx->generation != generation) {
        return false;
    }
    finder_sync_tick(ctx, now_ms);
    if (ctx->state != FINDER_SYNC_STATE_CONFIRMING) {
        return false;
    }
    if (!finder_sync_confirm_rect_contains(x, y) || ctx->confirm_armed) {
        ctx->confirm_armed = false;
        return false;
    }
    ctx->confirm_armed = true;
    return true;
}

void finder_sync_confirm_disarm(finder_sync_ctx_t *ctx)
{
    if (ctx != NULL) {
        ctx->confirm_armed = false;
    }
}

bool finder_sync_confirm_release(finder_sync_ctx_t *ctx, uint32_t generation,
                                 int x, int y, int touch_count, int64_t now_ms)
{
    if (ctx == NULL) {
        return false;
    }
    bool armed = ctx->confirm_armed;
    ctx->confirm_armed = false;
    if (!armed || ctx->state != FINDER_SYNC_STATE_CONFIRMING ||
        ctx->generation != generation) {
        return false;
    }
    finder_sync_tick(ctx, now_ms);
    if (ctx->state != FINDER_SYNC_STATE_CONFIRMING) {
        return false;
    }
    /* Release must be the single new contact that pressed inside; multi
     * finger contacts, stale presses and releases outside never trigger. */
    if (touch_count > 1 || !finder_sync_confirm_rect_contains(x, y)) {
        return false;
    }
    ctx->state = FINDER_SYNC_STATE_CONFIRM_PENDING;
    ctx->updated_ms = now_ms;
    ctx->reason[0] = '\0';
    copy_text(ctx->message, sizeof(ctx->message), "Sync submitted...");
    return true;
}

bool finder_sync_cancel(finder_sync_ctx_t *ctx, uint32_t generation,
                        int64_t now_ms)
{
    if (ctx == NULL || ctx->state != FINDER_SYNC_STATE_CONFIRMING ||
        ctx->generation != generation) {
        return false;
    }
    ctx->generation++;
    if (ctx->generation == 0) {
        ctx->generation = 1;
    }
    ctx->state = FINDER_SYNC_STATE_CANCELLED;
    ctx->confirm_armed = false;
    ctx->stop_after_confirm = false;
    ctx->updated_ms = now_ms;
    copy_text(ctx->reason, sizeof(ctx->reason), "cancelled_by_client");
    copy_text(ctx->message, sizeof(ctx->message), FINDER_SYNC_CANCELLED_TEXT);
    return true;
}

bool finder_sync_on_confirm_result(finder_sync_ctx_t *ctx, uint32_t generation,
                                   bool ok, bool accepted, bool unconfirmed,
                                   const char *message, const char *reason,
                                   int64_t now_ms)
{
    if (ctx == NULL || ctx->state != FINDER_SYNC_STATE_CONFIRM_PENDING ||
        ctx->generation != generation) {
        return false;
    }
    ctx->confirm_armed = false;
    ctx->updated_ms = now_ms;
    if (ok && accepted) {
        ctx->state = FINDER_SYNC_STATE_ACCEPTED;
        ctx->reason[0] = '\0';
        copy_text(ctx->message, sizeof(ctx->message),
                  FINDER_SYNC_ACCEPTED_TEXT);
        return true;
    }
    if (unconfirmed) {
        ctx->state = FINDER_SYNC_STATE_UNCONFIRMED;
        copy_text(ctx->reason, sizeof(ctx->reason),
                  reason != NULL && reason[0] != '\0' ? reason : "sync_unconfirmed");
        copy_text(ctx->message, sizeof(ctx->message),
                  FINDER_SYNC_UNCONFIRMED_TEXT);
        return true;
    }
    ctx->state = FINDER_SYNC_STATE_REJECTED;
    copy_text(ctx->reason, sizeof(ctx->reason),
              reason != NULL && reason[0] != '\0' ? reason : "sync_rejected");
    copy_text(ctx->message, sizeof(ctx->message),
              message != NULL && message[0] != '\0' ? message
                  : FINDER_SYNC_UNAVAILABLE_TEXT);
    return true;
}

void finder_sync_on_stop(finder_sync_ctx_t *ctx, int64_t now_ms)
{
    if (ctx == NULL) {
        return;
    }
    ctx->confirm_armed = false;
    switch (ctx->state) {
    case FINDER_SYNC_STATE_CONFIRM_PENDING:
        /* The confirm request may already be at the host/driver.  Keep its
         * result delivery intact, hide the confirmation page and never
         * claim the submitted Sync was revoked. */
        ctx->stop_after_confirm = true;
        ctx->updated_ms = now_ms;
        return;
    case FINDER_SYNC_STATE_PANEL:
    case FINDER_SYNC_STATE_SOLVING:
    case FINDER_SYNC_STATE_PREPARING:
    case FINDER_SYNC_STATE_CONFIRMING:
        clear_flow_locked(ctx, FINDER_SYNC_STATE_IDLE, now_ms,
                          "finder_stop", NULL);
        return;
    default:
        /* Terminal accepted/unconfirmed/rejected/expired/cancelled results
         * stay visible as their own result; STOP is reported separately. */
        ctx->updated_ms = now_ms;
        return;
    }
}

void finder_sync_on_link_lost(finder_sync_ctx_t *ctx)
{
    if (ctx == NULL) {
        return;
    }
    clear_flow_locked(ctx, FINDER_SYNC_STATE_IDLE, ctx->updated_ms,
                      "link_lost", NULL);
    ctx->intent_id[0] = '\0';
    ctx->solution_id[0] = '\0';
    ctx->job_id[0] = '\0';
}

void finder_sync_on_external_change(finder_sync_ctx_t *ctx, const char *reason)
{
    if (ctx == NULL) {
        return;
    }
    if (ctx->state == FINDER_SYNC_STATE_IDLE) {
        return;
    }
    clear_flow_locked(ctx, FINDER_SYNC_STATE_IDLE, ctx->updated_ms,
                      reason != NULL ? reason : "binding_changed", NULL);
    ctx->intent_id[0] = '\0';
}

void finder_sync_dismiss(finder_sync_ctx_t *ctx)
{
    if (ctx == NULL) {
        return;
    }
    if (ctx->state == FINDER_SYNC_STATE_CONFIRMING ||
        ctx->state == FINDER_SYNC_STATE_CONFIRM_PENDING) {
        return;
    }
    clear_flow_locked(ctx, FINDER_SYNC_STATE_IDLE, ctx->updated_ms, NULL, NULL);
}

bool finder_sync_confirm_visible(const finder_sync_ctx_t *ctx)
{
    return ctx != NULL && ctx->state == FINDER_SYNC_STATE_CONFIRMING;
}

bool finder_sync_any_modal_visible(const finder_sync_ctx_t *ctx)
{
    if (ctx == NULL) {
        return false;
    }
    return ctx->state == FINDER_SYNC_STATE_PANEL ||
           ctx->state == FINDER_SYNC_STATE_SOLVING ||
           ctx->state == FINDER_SYNC_STATE_PREPARING ||
           ctx->state == FINDER_SYNC_STATE_CONFIRMING;
}

bool finder_sync_in_progress(const finder_sync_ctx_t *ctx)
{
    if (ctx == NULL) {
        return false;
    }
    return ctx->state == FINDER_SYNC_STATE_SOLVING ||
           ctx->state == FINDER_SYNC_STATE_PREPARING ||
           ctx->state == FINDER_SYNC_STATE_CONFIRMING ||
           ctx->state == FINDER_SYNC_STATE_CONFIRM_PENDING;
}
