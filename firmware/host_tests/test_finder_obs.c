/* Phase 15R4 host test: SIM-only observability counters, bounded ring and
 * redacted summary (finder_obs.c).  Compiled with the host shim sdkconfig
 * (CONFIG_TOUCHUI_FINDER_SIM_STOP=1); pure C, no ESP-IDF. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "finder_obs.h"

static int g_fail = 0;
#define CHECK(x) do { if (!(x)) { fprintf(stderr, "FAIL %s:%d %s\n", __FILE__, __LINE__, #x); g_fail++; } } while (0)

int main(void)
{
    finder_obs_init("build-1", 5, 1000);
    uint32_t boot_events = finder_obs_count();   /* obs_init records one */
    CHECK(boot_events == 1);
    CHECK(finder_obs_counters()->dropped_events == 0);
    /* alias sanitiser strips non [A-Za-z0-9_.-] and bounds length */
    char alias[FINDER_OBS_ALIAS_MAX];
    finder_obs_copy_alias(alias, "t01/stop:x \"weird\" 0123456789abcdef");
    CHECK(strchr(alias, '/') == NULL && strchr(alias, ' ') == NULL &&
          strchr(alias, '"') == NULL);
    CHECK(strlen(alias) < FINDER_OBS_ALIAS_MAX);

    /* bounded ring: more than capacity events keeps only capacity */
    for (uint32_t i = 0; i < FINDER_OBS_RING_CAPACITY + 10; i++) {
        char ev[24];
        snprintf(ev, sizeof(ev), "ev_%lu", (unsigned long)i);
        CHECK(finder_obs_event(FINDER_OBS_SRC_UI, "t1", ev, (int64_t)i, "ok", "r"));
    }
    CHECK(finder_obs_count() == FINDER_OBS_RING_CAPACITY);
    CHECK(finder_obs_counters()->dropped_events == 10 + boot_events);
    finder_obs_event_t first, last;
    CHECK(finder_obs_get(0, &first));
    CHECK(finder_obs_get(FINDER_OBS_RING_CAPACITY - 1, &last));
    CHECK(strcmp(first.event, "ev_10") == 0);
    CHECK(strcmp(last.event, "ev_73") == 0);
    CHECK(!finder_obs_get(FINDER_OBS_RING_CAPACITY, &last));

    /* counters */
    finder_obs_note_touch_sample(1, false, true, false);
    finder_obs_note_touch_sample(2, true, false, false);
    finder_obs_note_touch_sample(0, false, false, true);
    finder_obs_note_touch_lost();
    finder_obs_note_stop_press(5, 1, 10);   /* STARTED */
    finder_obs_note_stop_press(4, 1, 11);   /* ALREADY_ACTIVE */
    finder_obs_note_stop_press(3, 0, 12);   /* UNAVAILABLE */
    finder_obs_note_stop_sent(13);
    finder_obs_note_stop_send_failed("tx_failed", 14);
    finder_obs_note_stop_resp(true, "", 15);
    finder_obs_note_stop_resp(false, "bad_seq", 16);
    finder_obs_note_stop_final(3, "", 17);
    finder_obs_note_stop_final(4, "timeout", 18);
    finder_obs_note_ui_render(true, true, false, FINDER_OBS_SRC_UI, "", 19);
    finder_obs_note_ui_commit(3, 1, 20);
    const finder_obs_counters_t *c = finder_obs_counters();
    CHECK(c->touch_samples == 3);
    CHECK(c->touch_read_errors == 1);
    CHECK(c->touch_press_edges == 1);
    CHECK(c->touch_release_edges == 1);
    CHECK(c->touch_max_points == 2);
    CHECK(c->lost_samples == 1);
    CHECK(c->stop_press_accepted == 1);
    CHECK(c->stop_press_merged == 1);
    CHECK(c->stop_press_rejected == 1);
    CHECK(c->stop_sent == 1);
    CHECK(c->stop_send_failed == 1);
    CHECK(c->stop_resp_matched == 1);
    CHECK(c->stop_resp_rejected == 1);
    CHECK(c->stop_timeout_commits == 1);
    CHECK(c->stop_final_states[3] == 1 && c->stop_final_states[4] == 1);
    CHECK(c->render_calls == 1 && c->ui_commits == 1);

    /* summary JSON: redacted, parse-free checks for required fields and
     * absence of raw secrets / long hex / quotes breaking JSON. */
    static char buf[8192];
    size_t n = finder_obs_summary_json(buf, sizeof(buf), 5000);
    CHECK(n > 0 && n < sizeof(buf));
    const char *must[] = {
        "\"v\":2", "\"build\":\"build-1\"", "\"boot_reason\":5",
        "\"ring_cap\":64", "\"dropped\":", "\"lost_samples\":1",
        "\"touch_samples\":3", "\"timeout_commits\":1",
        "\"events_tail\":[", "\"alias\":\"t1\"", "\"event\":\"ev_73\"",
    };
    for (size_t i = 0; i < sizeof(must) / sizeof(must[0]); i++) {
        CHECK(strstr(buf, must[i]) != NULL);
    }
    /* small buffer -> 0 (no partial JSON) */
    char tiny[63];
    CHECK(finder_obs_summary_json(tiny, sizeof(tiny), 5000) == 0);
    /* build id / alias sanitisation: injected quotes cannot break JSON */
    finder_obs_init("bad\"id\\x", 1, 2);
    finder_obs_event(FINDER_OBS_SRC_UI, "a\"b", "e\"v", 3, "r\"x", "q\\y");
    n = finder_obs_summary_json(buf, sizeof(buf), 4);
    CHECK(n > 0);
    CHECK(strstr(buf, "\"build\":\"bad_id_x\"") != NULL);
    CHECK(strstr(buf, "\"alias\":\"a_b\"") != NULL);

    /* ---- Phase 15R4A-5: generations, round aliases, render dedupe, export */
    {
        static finder_obs_export_buf_t xb;
        char needle[96];
        /* a fresh session with no prior boot (boot 1) */
        finder_obs_init("b2", 3, 100);
        uint32_t ba1 = finder_obs_boot_alias();
        finder_obs_set_link_generation(9);
        finder_obs_op_begin("stop1", 7);
        CHECK(finder_obs_event(FINDER_OBS_SRC_STOP_TRIGGER, "", "press", 110, "started", "") );
        finder_obs_event_t e;
        CHECK(finder_obs_get(1, &e));
        CHECK(strcmp(e.op_alias, "stop1") == 0 && e.op_generation == 7 && e.seq == 2);
        CHECK(e.boot_alias == ba1 && ba1 != 0 && e.link_generation == 9);
        /* render dedupe: identical repeated states only update counters */
        for (int i = 0; i < 100; i++) {
            finder_obs_note_ui_render(true, true, false, FINDER_OBS_SRC_UI, "", 200 + i);
        }
        CHECK(finder_obs_counters()->render_calls == 100);
        CHECK(finder_obs_counters()->render_skipped == 99);
        CHECK(finder_obs_count() == 3);   /* boot + press + one ui_render */
        /* a state change records the closed state marker + the new state */
        finder_obs_note_ui_render(true, false, true, FINDER_OBS_SRC_UI, "inflight", 400);
        CHECK(finder_obs_count() == 5);
        CHECK(finder_obs_get(3, &e) && strcmp(e.event, "ui_render") == 0 &&
              strcmp(e.result, "marker") == 0 && strcmp(e.reason, "x5_") == 0 &&
              e.monotonic_ms == 200);
        CHECK(finder_obs_get(4, &e) && strcmp(e.result, "suppressed") == 0 &&
              strcmp(e.reason, "inflight") == 0 && e.monotonic_ms == 400);
        /* incremental export into the in-memory receiver.  The first
         * document of the image opens session 1 and reports reset_detected
         * once (a boot-time session record, never an event) */
        finder_obs_export_json(&xb, sizeof(xb.text), true, 500);
        CHECK(xb.info.ok && xb.info.events == 5 && xb.info.lost == 0);
        CHECK(strstr(xb.text, "\"type\":\"finder_obs_export\"") != NULL);
        CHECK(strstr(xb.text, "\"op_alias\":\"stop1\"") != NULL);
        CHECK(strstr(xb.text, "\"op_generation\":7") != NULL);
        CHECK(xb.info.reset_detected == true);
        CHECK(strstr(xb.text, "\"session\":1") != NULL);
        CHECK(strstr(xb.text, "\"reset_detected\":true") != NULL);
        CHECK(strstr(xb.text, "\"boot_lost\"") == NULL);
        /* nothing new: second incremental export is empty, cursor advances
         * and the session record is not repeated */
        finder_obs_export_json(&xb, sizeof(xb.text), true, 600);
        CHECK(xb.info.reset_detected == false);
        CHECK(xb.info.ok && xb.info.events == 0 && xb.info.skipped == 5);
        CHECK(strstr(xb.text, "\"reset_detected\":false") != NULL);
        /* overflow before export: ev00..ev15 of stop2 were overwritten; the
         * gap marker is emitted exactly once, 64 events follow.  Event
         * indexes are cumulative across boots of the image (the earlier
         * boot and its events retired indexes 0..4, b2 starts at 5; the
         * earlier test prefix also retired one seq): the gap is reported in
         * that index space, never reused. */
        finder_obs_op_begin("stop2", 8);
        for (int i = 0; i < 80; i++) {
            char nm[24];
            snprintf(nm, sizeof(nm), "ev%02d", i);
            finder_obs_event(FINDER_OBS_SRC_UI, "", nm, 700 + i, "ok", "r");
        }
        finder_obs_export_json(&xb, sizeof(xb.text), true, 900);
        CHECK(xb.info.ok && xb.info.events == 64 && xb.info.lost == 16);
        CHECK(strstr(xb.text, "\"marker\":\"lost\"") != NULL);
        CHECK(strstr(xb.text, "\"result\":\"events_lost\"") != NULL);
        CHECK(strstr(xb.text, "\"gap_first_seq\":94,\"gap_last_seq\":109") != NULL);
        CHECK(strstr(xb.text, "\"unexported\":0") != NULL);
        finder_obs_export_json(&xb, sizeof(xb.text), true, 950);
        CHECK(xb.info.ok && xb.info.events == 0 && xb.info.lost == 16);
        CHECK(strstr(xb.text, "\"marker\":\"lost\"") == NULL);  /* never twice */
        /* receiver too small: the document is never handed out, the event
         * is counted truncated and its index fenced by the next call; the
         * cursor does not move because nothing was delivered */
        uint32_t before_exp = finder_obs_counters()->exported_events;
        finder_obs_event(FINDER_OBS_SRC_UI, "", "tail", 1000, "ok", "");
        finder_obs_export_json(&xb, 256, true, 1100);
        CHECK(!xb.info.ok && xb.info.bytes == 0 && xb.info.truncated == 1);
        CHECK(finder_obs_counters()->exported_events == before_exp);
        finder_obs_export_json(&xb, sizeof(xb.text), true, 1200);
        CHECK(xb.info.ok && xb.info.events == 1 && xb.info.truncated == 1);
        CHECK(strstr(xb.text, "\"marker\":\"truncated\"") != NULL);
        /* the fence is empty when the cursor reached the newest event: the
         * truncated event itself was delivered (tail is the last event) and
         * no index above it exists; the truncation stays counted */
        CHECK(strstr(xb.text, "\"fence_first_seq\":175,\"fence_last_seq\":174") != NULL);
        CHECK(strstr(xb.text, "\"event\":\"export_gap\"") == NULL);
        CHECK(strstr(xb.text, "\"event\":\"tail\",\"result\":\"ok\"") != NULL);
        /* the fence is emitted once; tail was delivered after it */
        finder_obs_export_json(&xb, sizeof(xb.text), true, 1300);
        CHECK(xb.info.ok && xb.info.events == 0 && xb.info.truncated == 1);
        CHECK(strstr(xb.text, "\"event\":\"export_gap\"") == NULL);
        CHECK(strstr(xb.text, "\"marker\":\"truncated\"") == NULL);
        /* third boot: new alias, reset detected, boot_lost reports the
         * replaced boot (b2 emitted 86 events, all accounted exported or
         * truncated); its events are indexed after everything before */
        finder_obs_init("b3", 4, 2000);
        finder_obs_set_link_generation(0);
        CHECK(finder_obs_boot_alias() != ba1 && finder_obs_boot_alias() != 0);
        finder_obs_op_begin("stop1", 1);
        CHECK(finder_obs_event(FINDER_OBS_SRC_STOP_TRIGGER, "", "press", 2001, "started", ""));
        finder_obs_export_json(&xb, sizeof(xb.text), true, 2100);
        CHECK(xb.info.ok && xb.info.reset_detected == true && xb.info.boot_alias == finder_obs_boot_alias());
        /* info.lost is the unresolved loss (boot_lost already applied):
         * 86 replaced seqs + 16 unexported from the overflow gap; the
         * cumulative counter (188) is in the document */
        CHECK(xb.info.events == 2 && xb.info.lost == 86 + 16 && xb.info.truncated == 1);
        CHECK(strstr(xb.text, "\"exported\":72,") != NULL);
        CHECK(strstr(xb.text, "\"session\":2") != NULL);
        snprintf(needle, sizeof(needle), "\"seq\":176,\"boot_alias\":%lu,\"link_generation\":0,\"op_alias\":\"stop1\"",
                 (unsigned long)finder_obs_boot_alias());
        CHECK(strstr(xb.text, needle) != NULL);
        snprintf(needle, sizeof(needle), "{\"seq\":0,\"marker\":\"lost\",\"boot_alias\":%lu,",
                 (unsigned long)finder_obs_boot_alias());
        CHECK(strstr(xb.text, needle) != NULL);
        CHECK(strstr(xb.text, "\"event\":\"boot_lost\",\"result\":\"events_lost\",\"value\":86,\"prev_boot_alias\":") != NULL);
        CHECK(strstr(xb.text, "\"prev_session\":1,") != NULL);
        /* nothing unexplained is left: every index of b2 was exported or
         * covered by the truncation fence, so the replacement carries no
         * export_gap, and the boot_lost covers the replaced boot's seqs */
        CHECK(strstr(xb.text, "\"event\":\"export_gap\"") == NULL);
        CHECK(strstr(xb.text, "\"lost\":188,") != NULL);
        /* the replacement record is not repeated by the next export */
        finder_obs_export_json(&xb, sizeof(xb.text), true, 2200);
        CHECK(xb.info.ok && xb.info.events == 0 && xb.info.reset_detected == false);
        CHECK(strstr(xb.text, "\"boot_lost\"") == NULL && strstr(xb.text, "\"export_gap\"") == NULL);
        CHECK(xb.info.lost == 86 + 16);
        CHECK(strstr(xb.text, "\"lost\":102,") != NULL);
    }
    if (g_fail) {
        fprintf(stderr, "finder_obs: %d check(s) failed\n", g_fail);
        return 1;
    }
    printf("finder_obs: all checks passed\n");
    return 0;
}
