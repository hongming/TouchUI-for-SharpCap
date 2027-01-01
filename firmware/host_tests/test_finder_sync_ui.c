/* Phase 15E host C tests for the production SIM-only finder_sync_ui.c. */
#include "finder_sync_ui.h"

#include <stdio.h>
#include <string.h>

static int checks = 0;
#define CHECK(cond) do { \
    checks++; \
    if (!(cond)) { \
        fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
        return 1; \
    } \
} while (0)

static const char *OP = "abababababababababababababababab";
static const char *OP2 = "cdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcd";
static const char *INTENT = "efefefefefefefefefefefefefefefef";
static const char *SOL = "sol-15e-1";

static bool prepare_confirm(finder_sync_ctx_t *ctx, uint32_t *gen_out)
{
    uint32_t gen = 0;
    uint32_t ready_gen = 0;
    finder_sync_init(ctx);
    finder_sync_open_panel(ctx, true, "Sim Mount", "Default", 1000);
    if (!finder_sync_can_start(ctx)) return false;
    if (!finder_sync_begin_solve(ctx, OP, 1001, &gen)) return false;
    finder_sync_note_job(ctx, gen, SOL);
    if (!finder_sync_solve_finished(ctx, gen, true, true, SOL, 1002,
                                    &ready_gen)) {
        return false;
    }
    if (!finder_sync_prepare_allowed(ctx, ready_gen)) return false;
    if (!finder_sync_on_prepare_result(
            ctx, ready_gen, true, INTENT, SOL, 7.956958062373855,
            29.84842999592012, "Default", "Sim Mount", "J2000", 1.25, 15000.0,
            0.5797215378, true, 2.5, true, NULL, NULL, 1003)) {
        return false;
    }
    if (gen_out != NULL) *gen_out = ctx->generation;
    return true;
}

int main(void)
{
    CHECK(strcmp(FINDER_SYNC_LABEL_TEXT,
                 "Main scope center " "\xC2\xB7" " J2000") == 0);
    CHECK(strcmp(FINDER_SYNC_ACCEPTED_TEXT,
                 "Sync accepted " "\xC2\xB7" " Solve again") == 0);
    CHECK(strcmp(FINDER_SYNC_UNCONFIRMED_TEXT,
                 "Sync unconfirmed " "\xC2\xB7" " Check mount") == 0);
    CHECK(strcmp(FINDER_SYNC_WILL_UPDATE_TEXT,
                 "Mount pointing coordinates will be updated") == 0);
    CHECK(strcmp(FINDER_SYNC_TRACKING_REQUIRED_TEXT,
                 "\xE8\xAF\xB7\xE5\x85\x88\xE5\x9C\xA8\xE4\xB8\xBB"
                 "\xE6\x9C\xBA\xE7\xA1\xAE\xE8\xAE\xA4\xE8\xB7\x9F"
                 "\xE8\xB8\xAA") == 0);
    uint8_t rnd[16];
    for (int i = 0; i < 16; i++) rnd[i] = (uint8_t)(0x10 + i);
    char id[FINDER_SYNC_ID_BUF];
    finder_sync_format_hex_id(id, rnd);
    CHECK(strcmp(id, "101112131415161718191a1b1c1d1e1f") == 0);
    CHECK(finder_sync_valid_hex_id(id));
    CHECK(!finder_sync_valid_hex_id("ABABABABABABABABABABABABABABABAB"));
    CHECK(!finder_sync_valid_hex_id("abab"));
    CHECK(!finder_sync_valid_hex_id(NULL));
    CHECK(finder_sync_valid_solution_id("sol-15e-1"));
    CHECK(finder_sync_valid_solution_id("A.b_c:d-1"));
    CHECK(!finder_sync_valid_solution_id("-bad"));
    CHECK(!finder_sync_valid_solution_id("bad id"));
    CHECK(!finder_sync_valid_solution_id("bad\"id"));
    CHECK(!finder_sync_valid_solution_id(NULL));

    char json[256];
    CHECK(finder_sync_format_prepare_params(json, sizeof(json), SOL, OP) > 0);
    CHECK(strcmp(json,
        "{\"solution_id\":\"sol-15e-1\",\"operation_id\":\"abababababababababababababababab\"}") == 0);
    CHECK(finder_sync_format_confirm_params(json, sizeof(json), INTENT, OP) > 0);
    CHECK(strcmp(json,
        "{\"intent_id\":\"efefefefefefefefefefefefefefefef\",\"operation_id\":\"abababababababababababababababab\"}") == 0);
    CHECK(finder_sync_format_cancel_params(json, sizeof(json), INTENT, OP) > 0);
    CHECK(finder_sync_format_status_params(json, sizeof(json), OP) > 0);
    CHECK(strcmp(json, "{\"operation_id\":\"abababababababababababababababab\"}") == 0);
    CHECK(finder_sync_format_prepare_params(json, sizeof(json), "bad id", OP) == 0);
    CHECK(json[0] == '\0');
    CHECK(finder_sync_format_prepare_params(json, sizeof(json), SOL, "UPPER") == 0);
    CHECK(finder_sync_format_confirm_params(json, sizeof(json), "bad", OP) == 0);
    CHECK(finder_sync_format_confirm_params(json, 8, INTENT, OP) == 0);
    CHECK(finder_sync_format_status_params(json, sizeof(json), "bad") == 0);

    /* Geometry separation from STOP and original Solve dock. */
    CHECK(!(FINDER_SYNC_CONFIRM_X < 532 + 176 &&
            FINDER_SYNC_CONFIRM_X + FINDER_SYNC_CONFIRM_W > 532 &&
            FINDER_SYNC_CONFIRM_Y < 440 + 136 &&
            FINDER_SYNC_CONFIRM_Y + FINDER_SYNC_CONFIRM_H > 440));
    CHECK(FINDER_SYNC_CONFIRM_X + FINDER_SYNC_CONFIRM_W < 532);
    /* Separated from the original dock Solve rectangle (8,596,229,84). */
    CHECK(FINDER_SYNC_CONFIRM_Y + FINDER_SYNC_CONFIRM_H < 596);
    CHECK(FINDER_SYNC_ENTRY_Y + FINDER_SYNC_ENTRY_H < 596);
    CHECK(!(FINDER_SYNC_ENTRY_X < 532 + 176 &&
            FINDER_SYNC_ENTRY_X + FINDER_SYNC_ENTRY_W > 532 &&
            FINDER_SYNC_ENTRY_Y < 440 + 136 &&
            FINDER_SYNC_ENTRY_Y + FINDER_SYNC_ENTRY_H > 440));
    CHECK(finder_sync_confirm_rect_contains(
        FINDER_SYNC_CONFIRM_X + 10, FINDER_SYNC_CONFIRM_Y + 10));
    CHECK(!finder_sync_confirm_rect_contains(600, 500));

    /* Uncalibrated panel cannot start. */
    finder_sync_ctx_t ctx;
    uint32_t gen = 0;
    finder_sync_init(&ctx);
    finder_sync_open_panel(&ctx, false, "Sim Mount", "Default", 100);
    CHECK(ctx.state == FINDER_SYNC_STATE_PANEL);
    CHECK(!finder_sync_can_start(&ctx));
    CHECK(strcmp(ctx.message, FINDER_SYNC_UNCALIBRATED_TEXT) == 0);
    CHECK(!finder_sync_begin_solve(&ctx, OP, 101, &gen));

    /* Old cached solve cannot advance or open confirmation. */
    finder_sync_init(&ctx);
    finder_sync_open_panel(&ctx, true, "Sim Mount", "Default", 1000);
    CHECK(finder_sync_begin_solve(&ctx, OP, 1001, &gen));
    finder_sync_note_job(&ctx, gen, SOL);
    uint32_t stale_gen = 0;
    CHECK(!finder_sync_solve_finished(&ctx, gen, true, true, "old-job", 1002,
                                      &stale_gen));
    CHECK(ctx.state == FINDER_SYNC_STATE_REJECTED);
    CHECK(prepare_confirm(&ctx, &gen));
    CHECK(ctx.state == FINDER_SYNC_STATE_CONFIRMING);
    CHECK(finder_sync_confirm_visible(&ctx));
    CHECK(strcmp(ctx.intent_id, INTENT) == 0);

    /* New touch press + release inside confirmation rect triggers once. */
    int cx = FINDER_SYNC_CONFIRM_X + 20;
    int cy = FINDER_SYNC_CONFIRM_Y + 20;
    CHECK(!finder_sync_confirm_release(&ctx, gen, cx, cy, 0, 1010));
    CHECK(finder_sync_confirm_press(&ctx, gen, cx, cy, 1010));
    CHECK(!finder_sync_confirm_press(&ctx, gen, cx, cy, 1011)); /* dup press */
    CHECK(finder_sync_confirm_press(&ctx, gen, cx, cy, 1012));
    CHECK(!finder_sync_confirm_release(&ctx, gen, cx, cy, 2, 1013)); /* 2 fingers */
    CHECK(ctx.state == FINDER_SYNC_STATE_CONFIRMING);
    CHECK(!finder_sync_confirm_press(&ctx, gen, 10, 10, 1014)); /* outside */
    CHECK(finder_sync_confirm_press(&ctx, gen, cx, cy, 1015));
    CHECK(!finder_sync_confirm_release(&ctx, gen, 10, 10, 0, 1016)); /* slipped out */
    CHECK(ctx.state == FINDER_SYNC_STATE_CONFIRMING);
    CHECK(finder_sync_confirm_press(&ctx, gen, cx, cy, 1017));
    CHECK(finder_sync_confirm_release(&ctx, gen, cx, cy, 0, 1018));
    CHECK(ctx.state == FINDER_SYNC_STATE_CONFIRM_PENDING);
    CHECK(!finder_sync_confirm_visible(&ctx));
    CHECK(!finder_sync_confirm_release(&ctx, gen, cx, cy, 0, 1019));
    /* One response settles; duplicate/late result cannot re-execute. */
    CHECK(finder_sync_on_confirm_result(&ctx, gen, false, false, true,
                                        "timeout", "network", 1020) == true);
    CHECK(ctx.state == FINDER_SYNC_STATE_UNCONFIRMED);
    CHECK(strcmp(ctx.message, FINDER_SYNC_UNCONFIRMED_TEXT) == 0);
    CHECK(!finder_sync_on_confirm_result(&ctx, gen, true, true, false,
                                         NULL, NULL, 1021));
    CHECK(ctx.state == FINDER_SYNC_STATE_UNCONFIRMED);

    /* Accepted path. */
    CHECK(prepare_confirm(&ctx, &gen));
    CHECK(finder_sync_confirm_press(&ctx, gen, cx, cy, 2000));
    CHECK(finder_sync_confirm_release(&ctx, gen, cx, cy, 0, 2001));
    CHECK(finder_sync_on_confirm_result(&ctx, gen, true, true, false,
                                        NULL, NULL, 2002));
    CHECK(ctx.state == FINDER_SYNC_STATE_ACCEPTED);
    CHECK(strcmp(ctx.message, FINDER_SYNC_ACCEPTED_TEXT) == 0);
    CHECK(!finder_sync_confirm_visible(&ctx));

    /* Expiry during confirmation: no countdown auto-execute, no late touch. */
    CHECK(prepare_confirm(&ctx, &gen));
    finder_sync_tick(&ctx, ctx.expires_ms - 1);
    CHECK(ctx.state == FINDER_SYNC_STATE_CONFIRMING);
    finder_sync_tick(&ctx, ctx.expires_ms);
    CHECK(ctx.state == FINDER_SYNC_STATE_EXPIRED);
    CHECK(strcmp(ctx.message, FINDER_SYNC_EXPIRED_TEXT) == 0);
    CHECK(!finder_sync_confirm_press(&ctx, gen, cx, cy, ctx.expires_ms));
    CHECK(!finder_sync_confirm_release(&ctx, gen, cx, cy, 0, ctx.expires_ms));

    /* Cancel control. */
    CHECK(prepare_confirm(&ctx, &gen));
    CHECK(finder_sync_cancel(&ctx, gen, 3000));
    CHECK(ctx.state == FINDER_SYNC_STATE_CANCELLED);
    CHECK(!finder_sync_confirm_press(&ctx, gen, cx, cy, 3001));
    CHECK(!finder_sync_confirm_release(&ctx, gen, cx, cy, 0, 3002));

    /* STOP during solve: late success cannot open confirmation. */
    finder_sync_init(&ctx);
    finder_sync_open_panel(&ctx, true, "Sim Mount", "Default", 4000);
    CHECK(finder_sync_begin_solve(&ctx, OP, 4001, &gen));
    finder_sync_note_job(&ctx, gen, SOL);
    finder_sync_on_stop(&ctx, 4002);
    CHECK(ctx.state == FINDER_SYNC_STATE_IDLE);
    uint32_t ready_gen = 0;
    CHECK(!finder_sync_solve_finished(&ctx, gen, true, true, SOL, 4003,
                                      &ready_gen));
    CHECK(ctx.state == FINDER_SYNC_STATE_IDLE);
    CHECK(!finder_sync_prepare_allowed(&ctx, ready_gen));

    /* STOP after confirmation displayed: exits, late touch ignored. */
    CHECK(prepare_confirm(&ctx, &gen));
    CHECK(finder_sync_confirm_press(&ctx, gen, cx, cy, 5000));
    finder_sync_on_stop(&ctx, 5001);
    CHECK(ctx.state == FINDER_SYNC_STATE_IDLE);
    CHECK(!finder_sync_confirm_release(&ctx, gen, cx, cy, 0, 5002));
    CHECK(!finder_sync_on_confirm_result(&ctx, gen, true, true, false,
                                         NULL, NULL, 5003));

    /* Late prepare response after STOP ignored. */
    finder_sync_init(&ctx);
    finder_sync_open_panel(&ctx, true, "Sim Mount", "Default", 6000);
    CHECK(finder_sync_begin_solve(&ctx, OP, 6001, &gen));
    finder_sync_note_job(&ctx, gen, SOL);
    CHECK(finder_sync_solve_finished(&ctx, gen, true, true, SOL, 6002,
                                     &ready_gen));
    finder_sync_on_stop(&ctx, 6003);
    CHECK(ctx.state == FINDER_SYNC_STATE_IDLE);
    CHECK(!finder_sync_on_prepare_result(
        &ctx, ready_gen, true, INTENT, SOL, 7.9, 29.8, "Default", "Sim Mount",
        "J2000", 1.0, 15000.0, 0.0, false, 0.0, false, NULL, NULL, 6004));
    CHECK(ctx.state == FINDER_SYNC_STATE_IDLE);

    /* STOP while confirm request is already in flight: result still reported
     * separately, modal hidden, no revocation claim, no second submit. */
    CHECK(prepare_confirm(&ctx, &gen));
    CHECK(finder_sync_confirm_press(&ctx, gen, cx, cy, 7000));
    CHECK(finder_sync_confirm_release(&ctx, gen, cx, cy, 0, 7001));
    finder_sync_on_stop(&ctx, 7002);
    CHECK(ctx.state == FINDER_SYNC_STATE_CONFIRM_PENDING);
    CHECK(ctx.stop_after_confirm);
    CHECK(!finder_sync_confirm_visible(&ctx));
    CHECK(finder_sync_on_confirm_result(&ctx, gen, true, true, false,
                                        NULL, NULL, 7003));
    CHECK(ctx.state == FINDER_SYNC_STATE_ACCEPTED);
    CHECK(ctx.stop_after_confirm);
    CHECK(strcmp(ctx.message, FINDER_SYNC_ACCEPTED_TEXT) == 0);
    CHECK(!finder_sync_on_confirm_result(&ctx, gen, true, true, false,
                                         NULL, NULL, 7004));

    /* Link loss/reconnect never revives old confirmation or intent. */
    CHECK(prepare_confirm(&ctx, &gen));
    finder_sync_on_link_lost(&ctx);
    CHECK(ctx.state == FINDER_SYNC_STATE_IDLE);
    CHECK(ctx.intent_id[0] == '\0');
    CHECK(!finder_sync_confirm_press(&ctx, gen, cx, cy, 8000));
    CHECK(!finder_sync_on_prepare_result(
        &ctx, gen, true, INTENT, SOL, 7.9, 29.8, "Default", "Sim Mount",
        "J2000", 1.0, 15000.0, 0.0, false, 0.0, false, NULL, NULL, 8001));

    /* External change invalidates; host rejection message is kept. */
    CHECK(prepare_confirm(&ctx, &gen));
    finder_sync_on_external_change(&ctx, "optics_changed");
    CHECK(ctx.state == FINDER_SYNC_STATE_IDLE);
    CHECK(!finder_sync_confirm_release(&ctx, gen, cx, cy, 0, 9000));

    finder_sync_init(&ctx);
    finder_sync_open_panel(&ctx, true, "Sim Mount", "Default", 9100);
    CHECK(finder_sync_begin_solve(&ctx, OP, 9101, &gen));
    finder_sync_note_job(&ctx, gen, SOL);
    CHECK(finder_sync_solve_finished(&ctx, gen, true, true, SOL, 9102,
                                     &ready_gen));
    CHECK(!finder_sync_on_prepare_result(
        &ctx, ready_gen, false, NULL, NULL, 0, 0, NULL, NULL, NULL, 0, 0,
        0, false, 0, false, FINDER_SYNC_TRACKING_REQUIRED_TEXT,
        "tracking_required", 9103));
    CHECK(ctx.state == FINDER_SYNC_STATE_REJECTED);
    CHECK(strcmp(ctx.message, FINDER_SYNC_TRACKING_REQUIRED_TEXT) == 0);

    /* Stale/mismatched prepare response cannot open confirmation. */
    finder_sync_init(&ctx);
    finder_sync_open_panel(&ctx, true, "Sim Mount", "Default", 9200);
    CHECK(finder_sync_begin_solve(&ctx, OP2, 9201, &gen));
    finder_sync_note_job(&ctx, gen, SOL);
    CHECK(finder_sync_solve_finished(&ctx, gen, true, true, SOL, 9202,
                                     &ready_gen));
    CHECK(!finder_sync_on_prepare_result(
        &ctx, ready_gen + 1, true, INTENT, SOL, 7.9, 29.8, "Default",
        "Sim Mount", "J2000", 1.0, 15000.0, 0.0, false, 0.0, false,
        NULL, NULL, 9203));
    CHECK(ctx.state == FINDER_SYNC_STATE_PREPARING);
    CHECK(!finder_sync_on_prepare_result(
        &ctx, ready_gen, true, INTENT, "other-solution", 7.9, 29.8, "Default",
        "Sim Mount", "J2000", 1.0, 15000.0, 0.0, false, 0.0, false,
        NULL, NULL, 9204));
    CHECK(ctx.state == FINDER_SYNC_STATE_REJECTED);

    printf("finder_sync_ui: all checks passed (%d)\n", checks);
    return 0;
}
