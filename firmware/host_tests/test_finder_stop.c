#include <stdio.h>
#include <string.h>
#include "finder_stop.h"

static int failures = 0;
#define CHECK(cond) do { if (!(cond)) { \
    fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #cond); failures++; } } while (0)

static finder_stop_response_t valid_response(const finder_stop_ctx_t *ctx)
{
    finder_stop_response_t rx;
    memset(&rx, 0, sizeof(rx));
    rx.frame_is_resp = true;
    rx.authenticated = true;
    rx.seq = ctx->seq;
    rx.status = 200;
    rx.gateway_ok = true;
    rx.has_result = true;
    rx.has_accepted = true;
    rx.accepted = true;
    rx.has_stopped = true;
    rx.stopped = true;
    rx.has_link_generation = true;
    rx.link_generation = ctx->link_generation;
    rx.stop_id = ctx->stop_id;
    rx.device_id = ctx->device_id;
    rx.session_id = ctx->session_id;
    rx.state_text = "stopped";
    return rx;
}

int main(void)
{
    char id[FINDER_STOP_ID_BUF];
    const uint8_t rnd[16] = {0x00,0x11,0x22,0x33,0x44,0x55,0x66,0x77,
                             0x88,0x99,0xaa,0xbb,0xcc,0xdd,0xee,0xff};
    finder_stop_format_id(id, rnd);
    CHECK(strcmp(id, "00112233445566778899aabbccddeeff") == 0);
    CHECK(finder_stop_valid_id(id));
    CHECK(!finder_stop_valid_id("00112233445566778899AABBCCDDEEFF"));
    CHECK(!finder_stop_valid_id("001122"));
    CHECK(finder_stop_valid_token("device-0001", 64));
    CHECK(!finder_stop_valid_token("", 64));
    CHECK(!finder_stop_valid_token("bad space", 64));

    /* Production TX gate: a priority STOP blocks new ordinary starts until
     * the complete STOP frame is released; NULL is closed/safe. */
    finder_stop_tx_gate_t gate;
    finder_stop_tx_gate_init(&gate);
    CHECK(finder_stop_tx_ordinary_allowed(&gate));
    finder_stop_tx_request_priority(&gate);
    CHECK(!finder_stop_tx_ordinary_allowed(&gate));
    finder_stop_tx_request_priority(&gate);
    CHECK(!finder_stop_tx_ordinary_allowed(&gate));
    finder_stop_tx_complete_priority(&gate);
    CHECK(finder_stop_tx_ordinary_allowed(&gate));
    CHECK(!finder_stop_tx_ordinary_allowed(NULL));
    finder_stop_tx_gate_init(NULL);
    finder_stop_tx_request_priority(NULL);
    finder_stop_tx_complete_priority(NULL);

    /* Production request builder: exact body shape and bounded failure. */
    char request[512];
    size_t request_len = finder_stop_format_request(
        request, sizeof(request), "device-0001", id, "session-1", 7u);
    CHECK(request_len > 0 && request_len == strlen(request));
    CHECK(strstr(request, "\"method\":\"POST\"") != NULL);
    CHECK(strstr(request, "\"path\":\"/api/command\"") != NULL);
    CHECK(strstr(request, "\"command\":\"finder.stop\"") != NULL);
    CHECK(strstr(request, "\"stop_id\":\"00112233445566778899aabbccddeeff\"") != NULL);
    CHECK(strstr(request, "\"device_id\":\"device-0001\"") != NULL);
    CHECK(strstr(request, "\"session_id\":\"session-1\"") != NULL);
    CHECK(strstr(request, "\"link_generation\":7") != NULL);
    CHECK(finder_stop_format_request(request, 20, "device-0001", id,
                                     "session-1", 7u) == 0 && request[0] == '\0');
    CHECK(finder_stop_format_request(request, sizeof(request), "device-0001", id,
                                     "bad\"session", 7u) == 0);
    CHECK(finder_stop_format_request(NULL, 0, "device-0001", id,
                                     "session-1", 7u) == 0);

    finder_stop_ctx_t ctx;
    finder_stop_init(&ctx);
    CHECK(!finder_stop_is_active(&ctx));
    CHECK(strcmp(finder_stop_state_label(FINDER_STOP_REQUESTED), "STOP requested") == 0);
    CHECK(strcmp(finder_stop_state_label(FINDER_STOP_ACCEPTED), "Stopping\xE2\x80\xA6") == 0);
    CHECK(strcmp(finder_stop_state_label(FINDER_STOP_STOPPED), "Slew stopped") == 0);
    CHECK(strcmp(finder_stop_state_label(FINDER_STOP_UNCONFIRMED), "Stop unconfirmed") == 0);
    CHECK(strcmp(finder_stop_state_label(FINDER_STOP_UNAVAILABLE), "Stop unavailable") == 0);

    CHECK(finder_stop_begin(&ctx, id, "device-0001", "session-1", 7, 100, 1000, 5000));
    CHECK(ctx.state == FINDER_STOP_REQUESTED && finder_stop_is_active(&ctx));
    CHECK(ctx.deadline_ms == 6000);
    /* Duplicate press while in flight is merged, not a new generation. */
    uint32_t gen = ctx.generation;
    CHECK(!finder_stop_begin(&ctx, id, "device-0001", "session-1", 7, 101, 1100, 5000));
    CHECK(ctx.generation == gen && ctx.seq == 100);

    finder_stop_response_t rx = valid_response(&ctx);
    /* Stale/wrong bindings must never advance state. */
    rx.authenticated = false;
    CHECK(finder_stop_apply_response(&ctx, &rx, 1200) == FINDER_STOP_RX_IGNORED);
    rx = valid_response(&ctx); rx.frame_is_resp = false;
    CHECK(finder_stop_apply_response(&ctx, &rx, 1200) == FINDER_STOP_RX_IGNORED);
    rx = valid_response(&ctx); rx.seq = 99;
    CHECK(finder_stop_apply_response(&ctx, &rx, 1200) == FINDER_STOP_RX_IGNORED);
    rx = valid_response(&ctx); rx.link_generation = 8;
    CHECK(finder_stop_apply_response(&ctx, &rx, 1200) == FINDER_STOP_RX_IGNORED);
    rx = valid_response(&ctx); rx.has_link_generation = false;
    CHECK(finder_stop_apply_response(&ctx, &rx, 1200) == FINDER_STOP_RX_IGNORED);
    rx = valid_response(&ctx); rx.stop_id = "ffffffffffffffffffffffffffffffff";
    CHECK(finder_stop_apply_response(&ctx, &rx, 1200) == FINDER_STOP_RX_IGNORED);
    rx = valid_response(&ctx); rx.session_id = "session-old";
    CHECK(finder_stop_apply_response(&ctx, &rx, 1200) == FINDER_STOP_RX_IGNORED);
    rx = valid_response(&ctx); rx.device_id = "device-0002";
    CHECK(finder_stop_apply_response(&ctx, &rx, 1200) == FINDER_STOP_RX_IGNORED);
    rx = valid_response(&ctx); rx.status = 403;
    CHECK(finder_stop_apply_response(&ctx, &rx, 1200) == FINDER_STOP_RX_IGNORED);
    rx = valid_response(&ctx); rx.gateway_ok = false;
    CHECK(finder_stop_apply_response(&ctx, &rx, 1200) == FINDER_STOP_RX_IGNORED);
    rx = valid_response(&ctx); rx.has_stopped = false;
    CHECK(finder_stop_apply_response(&ctx, &rx, 1200) == FINDER_STOP_RX_IGNORED);
    rx = valid_response(&ctx); rx.stopped = false; rx.state_text = "stopped";
    CHECK(finder_stop_apply_response(&ctx, &rx, 1200) == FINDER_STOP_RX_IGNORED);
    CHECK(ctx.state == FINDER_STOP_REQUESTED && finder_stop_is_active(&ctx));

    rx = valid_response(&ctx);
    CHECK(finder_stop_apply_response(&ctx, &rx, 1300) == FINDER_STOP_RX_ACCEPTED);
    CHECK(ctx.state == FINDER_STOP_ACCEPTED && ctx.active);
    CHECK(ctx.accepted_ms == 1300 && ctx.has_final &&
          ctx.final_state == FINDER_STOP_STOPPED);
    /* Duplicate response while ACCEPTED is ignored. */
    CHECK(finder_stop_apply_response(&ctx, &rx, 1400) == FINDER_STOP_RX_IGNORED);
    CHECK(finder_stop_promote(&ctx));
    CHECK(ctx.state == FINDER_STOP_STOPPED && !finder_stop_is_active(&ctx));
    CHECK(!finder_stop_promote(&ctx));
    CHECK(!finder_stop_timeout(&ctx, 999999));

    /* Accepted but stopped=false becomes unconfirmed only after promote. */
    CHECK(finder_stop_begin(&ctx, id, "device-0001", "session-1", 7, 102, 2000, 5000));
    rx = valid_response(&ctx);
    rx.stopped = false;
    rx.state_text = "unconfirmed";
    CHECK(finder_stop_apply_response(&ctx, &rx, 2100) == FINDER_STOP_RX_ACCEPTED);
    CHECK(ctx.state == FINDER_STOP_ACCEPTED);
    CHECK(finder_stop_promote(&ctx));
    CHECK(ctx.state == FINDER_STOP_UNCONFIRMED && !ctx.active);
    CHECK(strcmp(ctx.reason, "host_unconfirmed") == 0);

    /* Host rejected (accepted=false) shows unavailable immediately. */
    CHECK(finder_stop_begin(&ctx, id, "device-0001", "session-1", 7, 103, 3000, 5000));
    rx = valid_response(&ctx);
    rx.accepted = false;
    CHECK(finder_stop_apply_response(&ctx, &rx, 3100) == FINDER_STOP_RX_UNAVAILABLE);
    CHECK(ctx.state == FINDER_STOP_UNAVAILABLE && !ctx.active);

    /* Timeout without any accepted response -> unconfirmed. */
    CHECK(finder_stop_begin(&ctx, id, "device-0001", "session-1", 7, 104, 4000, 5000));
    CHECK(!finder_stop_timeout(&ctx, 8999));
    CHECK(finder_stop_timeout(&ctx, 9000));
    CHECK(ctx.state == FINDER_STOP_UNCONFIRMED && !ctx.active);
    CHECK(strcmp(ctx.reason, "timeout") == 0);

    /* New press after terminal starts a new generation and stop_id. */
    char id2[FINDER_STOP_ID_BUF];
    uint8_t rnd2[16];
    memset(rnd2, 0x5A, sizeof(rnd2));
    finder_stop_format_id(id2, rnd2);
    CHECK(finder_stop_begin(&ctx, id2, "device-0001", "session-1", 8, 105, 9500, 5000));
    CHECK(ctx.generation == gen + 4);
    CHECK(ctx.state == FINDER_STOP_REQUESTED && ctx.active);
    /* A late response for the older generation/stop_id/seq cannot overwrite
     * the newer request (even if the seq matches the old request). */
    rx = valid_response(&ctx);
    rx.seq = 104;
    rx.stop_id = id;
    CHECK(finder_stop_apply_response(&ctx, &rx, 9600) == FINDER_STOP_RX_IGNORED);
    rx = valid_response(&ctx);
    rx.stop_id = id;
    CHECK(finder_stop_apply_response(&ctx, &rx, 9600) == FINDER_STOP_RX_IGNORED);
    CHECK(ctx.state == FINDER_STOP_REQUESTED && ctx.active &&
          ctx.seq == 105 && strcmp(ctx.stop_id, id2) == 0);

    /* Link loss: requested -> unavailable; accepted -> pending final. */
    CHECK(finder_stop_link_lost(&ctx, 9600, "link_lost"));
    CHECK(ctx.state == FINDER_STOP_UNAVAILABLE && !ctx.active);
    CHECK(finder_stop_begin(&ctx, id, "device-0001", "session-1", 8, 106, 9700, 5000));
    rx = valid_response(&ctx); rx.link_generation = 8;
    CHECK(finder_stop_apply_response(&ctx, &rx, 9800) == FINDER_STOP_RX_ACCEPTED);
    CHECK(finder_stop_link_lost(&ctx, 9900, "link_lost"));
    CHECK(ctx.state == FINDER_STOP_STOPPED && !ctx.active);

    /* Phase 15R3 deadline policy (timeout task deliberately NOT run). */
    /* deadline-1 commits; a later timeout does not erase it; promote works. */
    CHECK(finder_stop_begin(&ctx, id, "device-0001", "session-1", 9, 107, 10000, 5000));
    rx = valid_response(&ctx); rx.link_generation = 9;
    CHECK(finder_stop_apply_response(&ctx, &rx, 14999) == FINDER_STOP_RX_ACCEPTED);
    CHECK(ctx.state == FINDER_STOP_ACCEPTED && ctx.has_final &&
          ctx.final_state == FINDER_STOP_STOPPED && ctx.accept_ms == 14999);
    CHECK(!finder_stop_timeout(&ctx, 15000));
    CHECK(finder_stop_promote(&ctx));
    CHECK(ctx.state == FINDER_STOP_STOPPED && !ctx.active);
    /* deadline exactly and deadline+1: Unconfirmed, never promotable. */
    CHECK(finder_stop_begin(&ctx, id, "device-0001", "session-1", 9, 108, 20000, 5000));
    CHECK(finder_stop_apply_response(&ctx, &rx, 25000) == FINDER_STOP_RX_IGNORED);
    CHECK(ctx.state == FINDER_STOP_UNCONFIRMED && !ctx.active && !ctx.has_final);
    CHECK(strcmp(ctx.reason, "timeout") == 0);
    CHECK(!finder_stop_promote(&ctx));
    CHECK(finder_stop_apply_response(&ctx, &rx, 25001) == FINDER_STOP_RX_IGNORED);
    CHECK(ctx.state == FINDER_STOP_UNCONFIRMED);
    CHECK(!finder_stop_timeout(&ctx, 25002));
    CHECK(finder_stop_begin(&ctx, id, "device-0001", "session-1", 9, 109, 30000, 5000));
    CHECK(finder_stop_apply_response(&ctx, &rx, 35001) == FINDER_STOP_RX_IGNORED);
    CHECK(ctx.state == FINDER_STOP_UNCONFIRMED && !ctx.active);
    CHECK(!finder_stop_promote(&ctx));

    /* Touch policy: down-only inside button, no drag-in or held repeats. */
    finder_stop_touch_state_t ts;
    finder_stop_touch_result_t tr;
    finder_stop_touch_reset(&ts);
    int xs[5] = {100, 0, 0, 0, 0};
    int ys[5] = {100, 0, 0, 0, 0};
    const int RX = 532, RY = 440, RW = 176, RH = 136;
    /* Touch starts outside, then drags into button: no trigger. */
    xs[0] = 100; ys[0] = 100;
    finder_stop_touch_update(&ts, 1, xs, ys, RX, RY, RW, RH, &tr);
    CHECK(!tr.trigger && !tr.consume_gesture);
    xs[0] = RX + 10; ys[0] = RY + 10;
    finder_stop_touch_update(&ts, 1, xs, ys, RX, RY, RW, RH, &tr);
    CHECK(!tr.trigger);
    /* Lift, then fresh press inside button triggers once and consumes gesture. */
    finder_stop_touch_update(&ts, 0, xs, ys, RX, RY, RW, RH, &tr);
    xs[0] = RX + 10; ys[0] = RY + 10;
    finder_stop_touch_update(&ts, 1, xs, ys, RX, RY, RW, RH, &tr);
    CHECK(tr.trigger && tr.consume_gesture);
    finder_stop_touch_update(&ts, 1, xs, ys, RX, RY, RW, RH, &tr);
    CHECK(!tr.trigger && tr.consume_gesture);
    /* Second finger pressed on STOP while first is still held: no duplicate. */
    xs[1] = RX + 50; ys[1] = RY + 50;
    finder_stop_touch_update(&ts, 2, xs, ys, RX, RY, RW, RH, &tr);
    CHECK(!tr.trigger && tr.consume_gesture);
    /* Existing preview pinch with a new independent finger on STOP triggers. */
    finder_stop_touch_update(&ts, 0, xs, ys, RX, RY, RW, RH, &tr);
    xs[0] = 100; ys[0] = 100;
    finder_stop_touch_update(&ts, 1, xs, ys, RX, RY, RW, RH, &tr);
    CHECK(!tr.trigger);
    xs[1] = 120; ys[1] = 100;
    finder_stop_touch_update(&ts, 2, xs, ys, RX, RY, RW, RH, &tr);
    CHECK(!tr.trigger && !tr.consume_gesture);
    xs[2] = RX + 20; ys[2] = RY + 20;
    finder_stop_touch_update(&ts, 3, xs, ys, RX, RY, RW, RH, &tr);
    /* Phase 15R1: a triggered STOP consumes that whole gesture (including
     * the other fingers) until every finger lifts. */
    CHECK(tr.trigger && tr.consume_gesture);
    finder_stop_touch_update(&ts, 3, xs, ys, RX, RY, RW, RH, &tr);
    CHECK(!tr.trigger && tr.consume_gesture);
    finder_stop_touch_update(&ts, 0, xs, ys, RX, RY, RW, RH, &tr);
    CHECK(!tr.consume_gesture);
    /* Wake-swallow reset: contact present during reset cannot later trigger. */
    xs[0] = RX + 10; ys[0] = RY + 10;
    finder_stop_touch_reset(&ts);
    finder_stop_touch_update(&ts, 1, xs, ys, RX, RY, RW, RH, &tr);
    CHECK(tr.trigger); /* fresh press after wake release (count 0) is valid */


    /* ---- Phase 15R1: shared visibility / hit / gated touch judgement ---- */
    {
        finder_stop_interact_t in;
        finder_stop_view_t v;
        memset(&in, 0, sizeof(in));
        in.x = 510; in.y = 2; in.w = 180; in.h = 80;
        in.screen_on = true; in.wake_settled = true; in.control_ready = true;
        in.available = true; in.state = FINDER_STOP_IDLE;

        /* Screen rectangle judgement: corners in / edges +/- 1 px / center. */
        CHECK(finder_stop_rect_contains(510, 2, 510, 2, 180, 80));
        CHECK(finder_stop_rect_contains(689, 81, 510, 2, 180, 80));
        CHECK(finder_stop_rect_contains(599, 41, 510, 2, 180, 80));
        CHECK(!finder_stop_rect_contains(509, 2, 510, 2, 180, 80));
        CHECK(!finder_stop_rect_contains(690, 40, 510, 2, 180, 80));
        CHECK(!finder_stop_rect_contains(510, 1, 510, 2, 180, 80));
        CHECK(!finder_stop_rect_contains(600, 82, 510, 2, 180, 80));
        CHECK(!finder_stop_rect_contains(600, 26, 510, 2, 180, 0));  /* no size */

        /* Hidden (screen off / not settled / no control): zero hit. */
        in.screen_on = false;
        finder_stop_view_eval(&in, &v);
        CHECK(v.visibility == FINDER_STOP_VIS_HIDDEN && !v.drawn && !v.hit_enabled);
        CHECK(!finder_stop_hit_test(&in, 600, 40));
        in.screen_on = true; in.wake_settled = false;
        CHECK(!finder_stop_hit_test(&in, 600, 40));
        in.wake_settled = true; in.control_ready = false;
        CHECK(!finder_stop_hit_test(&in, 600, 40));
        in.control_ready = true;

        /* Visible + available: once, first down only, not on drag-in. */
        finder_stop_view_eval(&in, &v);
        CHECK(v.visibility == FINDER_STOP_VIS_VISIBLE && v.drawn && v.hit_enabled);
        CHECK(v.shown_state == FINDER_STOP_IDLE &&
              strcmp(v.label, finder_stop_state_label(FINDER_STOP_IDLE)) == 0);
        CHECK(finder_stop_hit_test(&in, 510, 2) && finder_stop_hit_test(&in, 689, 81));
        CHECK(!finder_stop_hit_test(&in, 509, 2) && !finder_stop_hit_test(&in, 690, 81));
        /* +/- zoom buttons sit below STOP in SIM (screen y 178..234 and
         * 244..300); points there and just below the STOP edge never hit. */
        CHECK(!finder_stop_hit_test(&in, 680, 178) && !finder_stop_hit_test(&in, 680, 244));
        CHECK(!finder_stop_hit_test(&in, 680, 90));
        CHECK(finder_stop_rects_overlap(510, 2, 180, 80, 654, 178, 56, 56) == false);
        CHECK(finder_stop_rects_overlap(510, 2, 180, 80, 654, 244, 56, 56) == false);
        CHECK(finder_stop_rects_overlap(510, 2, 180, 80, 654, 62, 56, 56) == true);   /* old overlap */
        finder_stop_touch_state_t gs;
        finder_stop_touch_result_t gr;
        finder_stop_touch_reset(&gs);
        int px[5] = {0}, py[5] = {0};
        px[0] = 100; py[0] = 300;
        finder_stop_touch_update_gated(&gs, &in, 1, px, py, &gr);
        CHECK(!gr.trigger && !gr.consume_gesture && gr.inside_count == 0);
        px[0] = 600; py[0] = 40;   /* slide-in: no trigger */
        finder_stop_touch_update_gated(&gs, &in, 1, px, py, &gr);
        CHECK(!gr.trigger && !gr.consume_gesture && gr.inside_count == 1);
        finder_stop_touch_update_gated(&gs, &in, 0, px, py, &gr);
        CHECK(!gr.trigger);
        px[0] = 600; py[0] = 40;   /* first independent down: once */
        finder_stop_touch_update_gated(&gs, &in, 1, px, py, &gr);
        CHECK(gr.trigger && gr.consume_gesture);
        finder_stop_touch_update_gated(&gs, &in, 1, px, py, &gr);   /* hold */
        CHECK(!gr.trigger && gr.consume_gesture);
        px[1] = 650; py[1] = 60;    /* second finger: no duplicate */
        finder_stop_touch_update_gated(&gs, &in, 2, px, py, &gr);
        CHECK(!gr.trigger && gr.consume_gesture);
        finder_stop_touch_update_gated(&gs, &in, 0, px, py, &gr);
        CHECK(!gr.consume_gesture);
        px[0] = 600; py[0] = 40;    /* next independent press: once again */
        finder_stop_touch_update_gated(&gs, &in, 1, px, py, &gr);
        CHECK(gr.trigger);
        finder_stop_touch_update_gated(&gs, &in, 0, px, py, &gr);

        /* Extra finger on STOP during a two-finger preview pinch: triggers,
         * and the pinch fingers elsewhere are not consumed. */
        px[0] = 100; py[0] = 300; px[1] = 140; py[1] = 320;
        finder_stop_touch_update_gated(&gs, &in, 2, px, py, &gr);
        CHECK(!gr.trigger && !gr.consume_gesture);
        px[2] = 600; py[2] = 40;
        finder_stop_touch_update_gated(&gs, &in, 3, px, py, &gr);
        CHECK(gr.trigger && gr.consume_gesture);   /* STOP consumes this gesture */
        finder_stop_touch_update_gated(&gs, &in, 3, px, py, &gr);
        CHECK(!gr.trigger && gr.consume_gesture);
        finder_stop_touch_update_gated(&gs, &in, 0, px, py, &gr);
        CHECK(!gr.consume_gesture);

        /* Hidden with a finger inside: zero trigger, gesture not consumed by
         * STOP, and the held finger never triggers when it becomes visible. */
        in.screen_on = false;
        px[0] = 600; py[0] = 40;
        finder_stop_touch_update_gated(&gs, &in, 1, px, py, &gr);
        CHECK(!gr.trigger && !gr.consume_gesture && gr.inside_count == 0);
        in.screen_on = true;
        finder_stop_touch_update_gated(&gs, &in, 1, px, py, &gr);
        CHECK(!gr.trigger && gr.inside_count == 1);   /* latched */
        finder_stop_touch_update_gated(&gs, &in, 0, px, py, &gr);
        finder_stop_touch_update_gated(&gs, &in, 1, px, py, &gr);  /* fresh */
        CHECK(gr.trigger);
        /* Hidden with finger elsewhere: other controls keep their gesture. */
        finder_stop_touch_reset(&gs);
        in.screen_on = false;
        px[0] = 100; py[0] = 300;
        finder_stop_touch_update_gated(&gs, &in, 1, px, py, &gr);
        CHECK(!gr.trigger && !gr.consume_gesture);
        in.screen_on = true;
        CHECK(finder_stop_hit_test(&in, 600, 40));   /* no stale exclusion */
        finder_stop_touch_update_gated(&gs, &in, 0, px, py, &gr);
        CHECK(!gr.consume_gesture);

        /* Visible unavailable (no SIM link): local feedback only. */
        in.available = false;
        finder_stop_view_eval(&in, &v);
        CHECK(v.visibility == FINDER_STOP_VIS_UNAVAILABLE && v.drawn &&
              !v.hit_enabled == false);
        CHECK(v.shown_state == FINDER_STOP_UNAVAILABLE &&
              strcmp(v.label, "Stop unavailable") == 0);
        finder_stop_touch_reset(&gs);
        px[0] = 600; py[0] = 40;
        finder_stop_touch_update_gated(&gs, &in, 1, px, py, &gr);
        CHECK(!gr.trigger && gr.inside_count == 1);
        /* Held finger across unavailable -> available must lift first. */
        in.available = true;
        finder_stop_view_eval(&in, &v);
        CHECK(v.visibility == FINDER_STOP_VIS_VISIBLE);
        finder_stop_touch_update_gated(&gs, &in, 1, px, py, &gr);
        CHECK(!gr.trigger);
        finder_stop_touch_update_gated(&gs, &in, 0, px, py, &gr);
        finder_stop_touch_update_gated(&gs, &in, 1, px, py, &gr);
        CHECK(gr.trigger);
        finder_stop_touch_update_gated(&gs, &in, 0, px, py, &gr);

        /* In-flight and result labels stay distinct (no shared ellipsis). */
        in.in_flight = true; in.state = FINDER_STOP_REQUESTED;
        finder_stop_view_eval(&in, &v);
        CHECK(v.visibility == FINDER_STOP_VIS_BUSY && v.busy &&
              v.shown_state == FINDER_STOP_REQUESTED &&
              strcmp(v.label, "STOP requested") == 0);
        in.state = FINDER_STOP_ACCEPTED;
        finder_stop_view_eval(&in, &v);
        CHECK(v.busy && strcmp(v.label, "Stopping\xE2\x80\xA6") == 0);
        in.in_flight = false; in.state = FINDER_STOP_STOPPED;
        finder_stop_view_eval(&in, &v);
        CHECK(!v.busy && v.shown_state == FINDER_STOP_STOPPED &&
              strcmp(v.label, "Slew stopped") == 0);
        in.state = FINDER_STOP_UNCONFIRMED;
        finder_stop_view_eval(&in, &v);
        CHECK(v.shown_state == FINDER_STOP_UNCONFIRMED &&
              strcmp(v.label, "Stop unconfirmed") == 0);
        CHECK(strlen(finder_stop_state_label(FINDER_STOP_UNCONFIRMED)) <= 16);
        CHECK(strlen(finder_stop_state_label(FINDER_STOP_UNAVAILABLE)) <= 16);
        CHECK(strcmp(finder_stop_state_label(FINDER_STOP_UNCONFIRMED),
                     finder_stop_state_label(FINDER_STOP_UNAVAILABLE)) != 0);
        /* state-only unavailable with a usable link is not a finished
         * result; unavailable is driven by the link flag (checked above). */
        in.state = FINDER_STOP_IDLE;

        /* Occluded page: drawn (dims) but zero hit. */
        in.available = true; in.state = FINDER_STOP_IDLE; in.occluded = true;
        finder_stop_view_eval(&in, &v);
        CHECK(v.drawn && !v.hit_enabled && v.visibility == FINDER_STOP_VIS_UNAVAILABLE);
        CHECK(!finder_stop_hit_test(&in, 600, 40));
        in.occluded = false;

        /* Press judge outcomes. */
        CHECK(finder_stop_press_judge(0, 0) == FINDER_STOP_PRESS_IGNORED);
        CHECK(finder_stop_press_judge(FINDER_STOP_BLOCK_HIDDEN, 1) ==
              FINDER_STOP_PRESS_WAKE_ONLY);
        CHECK(finder_stop_press_judge(FINDER_STOP_BLOCK_NOT_READY, 1) ==
              FINDER_STOP_PRESS_NOT_READY);
        CHECK(finder_stop_press_judge(FINDER_STOP_BLOCK_OCCLUDED, 1) ==
              FINDER_STOP_PRESS_NOT_READY);
        CHECK(finder_stop_press_judge(0, 1) == FINDER_STOP_PRESS_STARTED);
        CHECK(strcmp(finder_stop_press_result_name(FINDER_STOP_PRESS_STARTED), "started") == 0);
        CHECK(strcmp(finder_stop_press_result_name(FINDER_STOP_PRESS_UNAVAILABLE), "unavailable") == 0);

    }

    if (failures == 0) {
        printf("finder_stop: all checks passed\n");
        return 0;
    }
    fprintf(stderr, "finder_stop: %d failure(s)\n", failures);
    return 1;
}
