/* Phase 15B SIM-only Finder STOP state machine (pure C, host-testable). */
#include "finder_stop.h"

#include <stdio.h>
#include <string.h>

static bool printable_range(const char *value, size_t minimum, size_t maximum)
{
    if (value == NULL) {
        return false;
    }
    size_t len = strlen(value);
    if (len < minimum || len > maximum) {
        return false;
    }
    for (size_t i = 0; i < len; i++) {
        unsigned char c = (unsigned char)value[i];
        if (c < 0x21 || c > 0x7E) {
            return false;
        }
    }
    return true;
}

bool finder_stop_valid_id(const char *id)
{
    if (id == NULL || strlen(id) != FINDER_STOP_ID_LEN) {
        return false;
    }
    for (size_t i = 0; i < FINDER_STOP_ID_LEN; i++) {
        char c = id[i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) {
            return false;
        }
    }
    return true;
}

bool finder_stop_valid_token(const char *value, size_t max_len)
{
    if (max_len == 0) {
        return false;
    }
    return printable_range(value, 1, max_len);
}

void finder_stop_tx_gate_init(finder_stop_tx_gate_t *gate)
{
    if (gate != NULL) {
        gate->stop_pending = false;
    }
}

void finder_stop_tx_request_priority(finder_stop_tx_gate_t *gate)
{
    if (gate != NULL) {
        gate->stop_pending = true;
    }
}

bool finder_stop_tx_ordinary_allowed(const finder_stop_tx_gate_t *gate)
{
    return gate != NULL && !gate->stop_pending;
}

void finder_stop_tx_complete_priority(finder_stop_tx_gate_t *gate)
{
    if (gate != NULL) {
        gate->stop_pending = false;
    }
}

size_t finder_stop_format_request_ex(char *out, size_t out_len,
                                     const char *device_id,
                                     const char *stop_id,
                                     const char *session_id,
                                     uint32_t link_generation,
                                     const char *finder_sim_request)
{
    if (out == NULL || out_len == 0 || !finder_stop_valid_id(stop_id) ||
        !printable_range(device_id, 8, FINDER_STOP_DEVICE_MAX) ||
        !printable_range(session_id, 1, FINDER_STOP_SESSION_MAX) ||
        finder_sim_request == NULL ||
        !finder_stop_valid_id(finder_sim_request) ||
        strchr(device_id, '"') != NULL || strchr(device_id, '\\') != NULL ||
        strchr(session_id, '"') != NULL || strchr(session_id, '\\') != NULL) {
        if (out != NULL && out_len > 0) {
            out[0] = '\0';
        }
        return 0;
    }
    /* Phase 15R2: every Finder write carries the capability binding of the
     * authenticated simulation channel (version + request key). */
    int written = snprintf(out, out_len,
        "{\"device_id\":\"%s\",\"method\":\"POST\",\"path\":\"/api/command\","
        "\"body\":{\"command\":\"finder.stop\",\"params\":{"
        "\"stop_id\":\"%s\",\"device_id\":\"%s\",\"session_id\":\"%s\","
        "\"link_generation\":%lu,\"finder_sim_version\":%d,"
        "\"finder_sim_request\":\"%s\"}},\"headers\":{}}",
        device_id, stop_id, device_id, session_id,
        (unsigned long)link_generation, FINDER_SIM_CAPABILITY_VERSION,
        finder_sim_request);
    if (written <= 0 || (size_t)written >= out_len) {
        out[0] = '\0';
        return 0;
    }
    return (size_t)written;
}

size_t finder_stop_format_request(char *out, size_t out_len,
                                  const char *device_id, const char *stop_id,
                                  const char *session_id,
                                  uint32_t link_generation)
{
    /* Legacy 4-field shape (pre-15R2 tests/fixtures); the firmware sends the
     * bound shape via finder_stop_format_request_ex(). */
    if (out == NULL || out_len == 0 || !finder_stop_valid_id(stop_id) ||
        !printable_range(device_id, 8, FINDER_STOP_DEVICE_MAX) ||
        !printable_range(session_id, 1, FINDER_STOP_SESSION_MAX) ||
        strchr(device_id, '"') != NULL || strchr(device_id, '\\') != NULL ||
        strchr(session_id, '"') != NULL || strchr(session_id, '\\') != NULL) {
        if (out != NULL && out_len > 0) {
            out[0] = '\0';
        }
        return 0;
    }
    int written = snprintf(out, out_len,
        "{\"device_id\":\"%s\",\"method\":\"POST\",\"path\":\"/api/command\","
        "\"body\":{\"command\":\"finder.stop\",\"params\":{"
        "\"stop_id\":\"%s\",\"device_id\":\"%s\",\"session_id\":\"%s\","
        "\"link_generation\":%lu}},\"headers\":{}}",
        device_id, stop_id, device_id, session_id,
        (unsigned long)link_generation);
    if (written <= 0 || (size_t)written >= out_len) {
        out[0] = '\0';
        return 0;
    }
    return (size_t)written;
}

void finder_stop_format_id(char out[FINDER_STOP_ID_BUF], const uint8_t random[16])
{
    static const char hex[] = "0123456789abcdef";
    if (out == NULL || random == NULL) {
        if (out != NULL) {
            out[0] = '\0';
        }
        return;
    }
    for (size_t i = 0; i < 16; i++) {
        out[i * 2] = hex[(random[i] >> 4) & 0x0F];
        out[i * 2 + 1] = hex[random[i] & 0x0F];
    }
    out[FINDER_STOP_ID_LEN] = '\0';
}

static void copy_reason(char *dst, size_t dst_len, const char *reason)
{
    if (dst == NULL || dst_len == 0) {
        return;
    }
    if (reason == NULL) {
        dst[0] = '\0';
        return;
    }
    snprintf(dst, dst_len, "%s", reason);
}

void finder_stop_init(finder_stop_ctx_t *ctx)
{
    if (ctx == NULL) {
        return;
    }
    memset(ctx, 0, sizeof(*ctx));
    ctx->state = FINDER_STOP_IDLE;
    ctx->final_state = FINDER_STOP_IDLE;
}

bool finder_stop_is_active(const finder_stop_ctx_t *ctx)
{
    return ctx != NULL && ctx->active &&
           (ctx->state == FINDER_STOP_REQUESTED ||
            ctx->state == FINDER_STOP_ACCEPTED);
}

bool finder_stop_begin(finder_stop_ctx_t *ctx, const char *stop_id,
                       const char *device_id, const char *session_id,
                       uint32_t link_generation, uint16_t seq,
                       int64_t now_ms, int64_t timeout_ms)
{
    if (ctx == NULL || finder_stop_is_active(ctx)) {
        return false;
    }
    if (!finder_stop_valid_id(stop_id) ||
        !printable_range(device_id, 8, FINDER_STOP_DEVICE_MAX) ||
        !printable_range(session_id, 1, FINDER_STOP_SESSION_MAX)) {
        return false;
    }
    if (timeout_ms <= 0) {
        timeout_ms = FINDER_STOP_TIMEOUT_MS;
    }
    ctx->generation++;
    if (ctx->generation == 0) {
        ctx->generation = 1;
    }
    snprintf(ctx->stop_id, sizeof(ctx->stop_id), "%s", stop_id);
    snprintf(ctx->device_id, sizeof(ctx->device_id), "%s", device_id);
    snprintf(ctx->session_id, sizeof(ctx->session_id), "%s", session_id);
    ctx->link_generation = link_generation;
    ctx->seq = seq;
    ctx->requested_ms = now_ms;
    ctx->deadline_ms = now_ms + timeout_ms;
    ctx->accepted_ms = 0;
    ctx->accept_ms = 0;
    ctx->expired_committed = false;
    ctx->has_final = false;
    ctx->final_state = FINDER_STOP_IDLE;
    ctx->state = FINDER_STOP_REQUESTED;
    ctx->active = true;
    ctx->reason[0] = '\0';
    return true;
}

const char *finder_stop_state_label(finder_stop_state_t state)
{
    switch (state) {
    case FINDER_STOP_REQUESTED: return "STOP requested";
    case FINDER_STOP_ACCEPTED: return "Stopping\xE2\x80\xA6";
    case FINDER_STOP_STOPPED: return "Slew stopped";
    case FINDER_STOP_UNCONFIRMED: return "Stop unconfirmed";
    case FINDER_STOP_UNAVAILABLE: return "Stop unavailable";
    case FINDER_STOP_IDLE:
    default: return "";
    }
}

static bool optional_state_consistent(const char *state_text, bool stopped)
{
    if (state_text == NULL || state_text[0] == '\0') {
        return true;
    }
    if (stopped) {
        return strcmp(state_text, "stopped") == 0;
    }
    return strcmp(state_text, "unconfirmed") == 0 ||
           strcmp(state_text, "stopping") == 0;
}

/* Phase 15R3: one terminal decision point.  While a request is still
 * waiting (REQUESTED), reaching the absolute deadline (now_ms >= deadline_ms)
 * turns it into Unconfirmed immediately and voids any promotable result, no
 * matter whether the background timeout task has run yet.  A response that
 * completed all checks strictly before the deadline keeps its committed
 * result (ACCEPTED with a final state waiting for the next UI refresh). */
static void finder_stop_expire_locked(finder_stop_ctx_t *ctx)
{
    ctx->state = FINDER_STOP_UNCONFIRMED;
    ctx->active = false;
    ctx->has_final = false;
    ctx->final_state = FINDER_STOP_IDLE;
    ctx->expired_committed = true;
    copy_reason(ctx->reason, sizeof(ctx->reason), "timeout");
}

finder_stop_rx_result_t finder_stop_apply_response(finder_stop_ctx_t *ctx,
                                                   const finder_stop_response_t *rx,
                                                   int64_t now_ms)
{
    if (ctx == NULL || rx == NULL) {
        return FINDER_STOP_RX_IGNORED;
    }
    if (!ctx->active) {
        return FINDER_STOP_RX_IGNORED;
    }
    if (ctx->state == FINDER_STOP_REQUESTED && now_ms >= ctx->deadline_ms) {
        /* Late arrival: the operation is already Unconfirmed.  Nothing a
         * late packet (success or otherwise) says can promote it. */
        finder_stop_expire_locked(ctx);
        return FINDER_STOP_RX_IGNORED;
    }
    if (ctx->state != FINDER_STOP_REQUESTED) {
        return FINDER_STOP_RX_IGNORED;
    }
    if (!rx->frame_is_resp || !rx->authenticated) {
        return FINDER_STOP_RX_IGNORED;
    }
    if (rx->seq != ctx->seq) {
        return FINDER_STOP_RX_IGNORED;
    }
    if (!rx->has_link_generation ||
        rx->link_generation != ctx->link_generation) {
        return FINDER_STOP_RX_IGNORED;
    }
    if (!finder_stop_valid_id(rx->stop_id) ||
        !printable_range(rx->device_id, 8, FINDER_STOP_DEVICE_MAX) ||
        !printable_range(rx->session_id, 1, FINDER_STOP_SESSION_MAX)) {
        return FINDER_STOP_RX_IGNORED;
    }
    if (strcmp(rx->stop_id, ctx->stop_id) != 0 ||
        strcmp(rx->device_id, ctx->device_id) != 0 ||
        strcmp(rx->session_id, ctx->session_id) != 0) {
        return FINDER_STOP_RX_IGNORED;
    }
    if (rx->status != 200 || !rx->gateway_ok || !rx->has_result ||
        !rx->has_accepted) {
        return FINDER_STOP_RX_IGNORED;
    }
    if (!rx->accepted) {
        ctx->state = FINDER_STOP_UNAVAILABLE;
        ctx->active = false;
        ctx->has_final = false;
        ctx->accept_ms = now_ms;
        ctx->accepted_ms = now_ms;
        copy_reason(ctx->reason, sizeof(ctx->reason), "host_rejected");
        return FINDER_STOP_RX_UNAVAILABLE;
    }
    if (!rx->has_stopped || !optional_state_consistent(rx->state_text, rx->stopped)) {
        return FINDER_STOP_RX_IGNORED;
    }
    /* Committed strictly before the deadline: keep the verified result even
     * if the UI only refreshes after the deadline. */
    ctx->state = FINDER_STOP_ACCEPTED;
    ctx->active = true;
    ctx->accept_ms = now_ms;
    ctx->accepted_ms = now_ms;
    ctx->has_final = true;
    ctx->final_state = rx->stopped ? FINDER_STOP_STOPPED : FINDER_STOP_UNCONFIRMED;
    copy_reason(ctx->reason, sizeof(ctx->reason),
                rx->stopped ? "" : "host_unconfirmed");
    return FINDER_STOP_RX_ACCEPTED;
}

bool finder_stop_promote(finder_stop_ctx_t *ctx)
{
    if (ctx == NULL || ctx->state != FINDER_STOP_ACCEPTED || !ctx->has_final) {
        return false;
    }
    ctx->state = ctx->final_state;
    ctx->active = false;
    ctx->has_final = false;
    ctx->final_state = FINDER_STOP_IDLE;
    return true;
}

bool finder_stop_timeout(finder_stop_ctx_t *ctx, int64_t now_ms)
{
    if (ctx == NULL || !ctx->active) {
        return false;
    }
    if (ctx->state == FINDER_STOP_REQUESTED && now_ms >= ctx->deadline_ms) {
        finder_stop_expire_locked(ctx);
        return true;
    }
    return false;
}

bool finder_stop_link_lost(finder_stop_ctx_t *ctx, int64_t now_ms,
                           const char *reason)
{
    (void)now_ms;
    if (ctx == NULL || !ctx->active) {
        return false;
    }
    if (ctx->state == FINDER_STOP_ACCEPTED) {
        if (ctx->has_final) {
            finder_stop_promote(ctx);
            return true;
        }
        ctx->state = FINDER_STOP_UNCONFIRMED;
        ctx->active = false;
        copy_reason(ctx->reason, sizeof(ctx->reason), "link_lost");
        return true;
    }
    ctx->state = FINDER_STOP_UNAVAILABLE;
    ctx->active = false;
    ctx->has_final = false;
    copy_reason(ctx->reason, sizeof(ctx->reason),
                reason != NULL ? reason : "link_lost");
    return true;
}

void finder_stop_touch_reset(finder_stop_touch_state_t *state)
{
    if (state == NULL) {
        return;
    }
    memset(state, 0, sizeof(*state));
}

/* Legacy entry point (Phase 15C/15E host fixtures): same gated judgement as
 * the firmware with a permanently visible, available screen rectangle.  The
 * firmware touch path only calls finder_stop_touch_update_gated(). */
void finder_stop_touch_update(finder_stop_touch_state_t *state,
                              int count, const int *xs, const int *ys,
                              int rect_x, int rect_y, int rect_w, int rect_h,
                              finder_stop_touch_result_t *out)
{
    finder_stop_interact_t in;
    memset(&in, 0, sizeof(in));
    in.screen_on = true;
    in.wake_settled = true;
    in.control_ready = true;
    in.x = rect_x;
    in.y = rect_y;
    in.w = rect_w;
    in.h = rect_h;
    in.available = true;
    in.state = FINDER_STOP_IDLE;
    finder_stop_touch_update_gated(state, &in, count, xs, ys, out);
}

bool finder_stop_rect_contains(int px, int py, int rx, int ry, int rw, int rh)
{
    return rw > 0 && rh > 0 && px >= rx && px < rx + rw &&
           py >= ry && py < ry + rh;
}

bool finder_stop_rects_overlap(int ax, int ay, int aw, int ah,
                               int bx, int by, int bw, int bh)
{
    return aw > 0 && ah > 0 && bw > 0 && bh > 0 &&
           ax < bx + bw && bx < ax + aw && ay < by + bh && by < ay + ah;
}

void finder_stop_view_eval(const finder_stop_interact_t *in,
                           finder_stop_view_t *out)
{
    if (out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    out->visibility = FINDER_STOP_VIS_HIDDEN;
    out->shown_state = FINDER_STOP_IDLE;
    out->label = finder_stop_state_label(FINDER_STOP_IDLE);
    if (in == NULL) {
        return;
    }
    bool drawable = in->w > 0 && in->h > 0;
    if (!in->screen_on || !in->wake_settled || !in->control_ready ||
        !drawable) {
        return;   /* hidden: no draw, no hit, no STOP action */
    }
    out->drawn = true;
    out->hit_enabled = !in->occluded;
    if (in->occluded) {
        /* Still drawn as status text, but a higher layer owns the region. */
        out->visibility = FINDER_STOP_VIS_UNAVAILABLE;
        out->shown_state = in->available ? FINDER_STOP_UNAVAILABLE
                                         : FINDER_STOP_UNAVAILABLE;
        out->label = finder_stop_state_label(FINDER_STOP_UNAVAILABLE);
        return;
    }
    if (in->in_flight) {
        out->visibility = FINDER_STOP_VIS_BUSY;
        out->busy = true;
        if (in->state == FINDER_STOP_ACCEPTED) {
            out->shown_state = FINDER_STOP_ACCEPTED;
        } else if (in->state == FINDER_STOP_REQUESTED) {
            out->shown_state = FINDER_STOP_REQUESTED;
        } else {
            out->shown_state = FINDER_STOP_ACCEPTED;
        }
    } else if (!in->available) {
        out->visibility = FINDER_STOP_VIS_UNAVAILABLE;
        out->shown_state = FINDER_STOP_UNAVAILABLE;
    } else {
        out->visibility = FINDER_STOP_VIS_VISIBLE;
        /* A finished result stays visible until the next explicit press. */
        out->shown_state = (in->state == FINDER_STOP_STOPPED ||
                            in->state == FINDER_STOP_UNCONFIRMED)
                               ? in->state
                               : FINDER_STOP_IDLE;
    }
    out->label = finder_stop_state_label(out->shown_state);
}

bool finder_stop_hit_test(const finder_stop_interact_t *in, int x, int y)
{
    if (in == NULL) {
        return false;
    }
    finder_stop_view_t v;
    finder_stop_view_eval(in, &v);
    if (!v.hit_enabled) {
        return false;
    }
    return finder_stop_rect_contains(x, y, in->x, in->y, in->w, in->h);
}

void finder_stop_touch_update_gated(finder_stop_touch_state_t *state,
                                    const finder_stop_interact_t *in,
                                    int count, const int *xs, const int *ys,
                                    finder_stop_touch_result_t *out)
{
    if (out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    if (state == NULL) {
        return;
    }
    if (count < 0) {
        count = 0;
    }
    if (count > FINDER_STOP_TOUCH_MAX) {
        count = FINDER_STOP_TOUCH_MAX;
    }
    finder_stop_view_t v;
    finder_stop_view_eval(in, &v);
    int inside = 0;
    if (xs != NULL && ys != NULL && v.hit_enabled) {
        for (int i = 0; i < count; i++) {
            /* Same rectangle judgement as rendering and hit testing. */
            if (finder_stop_hit_test(in, xs[i], ys[i])) {
                inside++;
            }
        }
    }
    out->count = count;
    out->inside_count = inside;
    if (!v.hit_enabled) {
        /* No hit eligibility on this page (hidden, black, wake swallow,
         * occluded): zero triggers.  Any contact lying inside the rectangle
         * is latched so it can never be re-read as a new press when the
         * button becomes hittable (capability revocation, wake release,
         * page return); a contact elsewhere does not latch (it belongs to
         * the other control) and no gesture is consumed outside. */
        state->down_latched = inside > 0;
        if (count == 0) {
            state->gesture_consumed = false;
        }
        state->prev_count = count;
        state->prev_inside = inside;
        out->consume_gesture = state->gesture_consumed;
        return;
    }
    if (inside == 0) {
        /* Visible/hittable but no finger on it: no hit, latch cleared. */
        state->down_latched = false;
        if (count == 0) {
            state->gesture_consumed = false;
        }
        state->prev_count = count;
        state->prev_inside = 0;
        /* A consumed STOP gesture stays consumed until every finger lifts;
         * otherwise the other controls keep their gesture (not our hit). */
        out->consume_gesture = state->gesture_consumed;
        return;
    }
    bool armed = v.visibility != FINDER_STOP_VIS_UNAVAILABLE;
    if (count == 0) {
        state->gesture_consumed = false;
    }
    if (state->down_latched) {
        /* Same gesture continues (including a finger held across a reset
         * whose contact count was not observed): never a new press. */
        out->consume_gesture = state->gesture_consumed;
        state->prev_count = count;
        state->prev_inside = inside;
        return;
    }
    if (count == 0) {
        state->gesture_consumed = false;
        state->prev_count = 0;
        state->prev_inside = 0;
        out->consume_gesture = false;
        return;
    }
    /* First poll with this contact inside the visible button. */
    state->down_latched = true;
    bool fresh_contact = (state->prev_count == 0 || count > state->prev_count);
    if (fresh_contact && armed) {
        /* FIRST independent down on the visible button triggers once:
         * no wait for lift, long press, double tap or second confirm. */
        out->trigger = true;
        state->gesture_consumed = true;
    }
    /* Unavailable: local feedback only (no trigger, no write, no queue);
     * the contact is still latched/consumed so it cannot leak into preview
     * gestures.  A finger already down when the button becomes unavailable
     * and then available again must lift first. */
    out->consume_gesture = state->gesture_consumed;
    state->prev_count = count;
    state->prev_inside = inside;
}

finder_stop_press_result_t finder_stop_press_judge(unsigned int blockers,
                                                   int count)
{
    if (count <= 0) {
        return FINDER_STOP_PRESS_IGNORED;
    }
    if (blockers & FINDER_STOP_BLOCK_HIDDEN) {
        return FINDER_STOP_PRESS_WAKE_ONLY;
    }
    if (blockers & (FINDER_STOP_BLOCK_NOT_READY | FINDER_STOP_BLOCK_OCCLUDED)) {
        return FINDER_STOP_PRESS_NOT_READY;
    }
    return FINDER_STOP_PRESS_STARTED;
}

const char *finder_stop_press_result_name(finder_stop_press_result_t r)
{
    switch (r) {
    case FINDER_STOP_PRESS_WAKE_ONLY: return "wake_only";
    case FINDER_STOP_PRESS_NOT_READY: return "not_ready";
    case FINDER_STOP_PRESS_UNAVAILABLE: return "unavailable";
    case FINDER_STOP_PRESS_ALREADY_ACTIVE: return "already_active";
    case FINDER_STOP_PRESS_STARTED: return "started";
    case FINDER_STOP_PRESS_IGNORED:
    default: return "ignored";
    }
}
