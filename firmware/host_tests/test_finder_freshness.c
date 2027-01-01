/* Host unit tests for preview freshness classification. */
#include "finder_freshness.h"

#include <stdio.h>
#include <string.h>

static int failures = 0;
#define CHECK(cond) do { \
    if (!(cond)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); failures++; } \
} while (0)

int main(void)
{
    finder_freshness_t f;
    finder_freshness_init(&f);
    CHECK(finder_freshness_classify(&f, 1000, true) == FINDER_PREVIEW_UNKNOWN);

    /* First frame with identity + exposure: live; USB rx tracked separately. */
    finder_freshness_note_usb_rx(&f, 1000);
    finder_freshness_note_frame(&f, 1000, "2026-12-24T12:00:00.1Z", 0,
                                50.0f, 120, "live");
    CHECK(finder_freshness_classify(&f, 1100, true) == FINDER_PREVIEW_LIVE);
    CHECK(f.last_new_frame_ms == 1000);
    CHECK(f.last_usb_rx_ms == 1000);
    CHECK(f.host_age_known && f.host_frame_age_ms == 120);

    /* Same frame identity arriving again (reused) does not count as a new
     * image frame; host state is authoritative. */
    finder_freshness_note_usb_rx(&f, 1600);
    finder_freshness_note_frame(&f, 1600, "2026-12-24T12:00:00.1Z", 1,
                                50.0f, 600, "stalled");
    CHECK(finder_freshness_classify(&f, 1700, true) == FINDER_PREVIEW_STALLED);
    CHECK(f.last_new_frame_ms == 1000);

    /* Local fallback (no host state): short exposure live then stalled. */
    finder_freshness_t g;
    finder_freshness_init(&g);
    finder_freshness_note_usb_rx(&g, 0);
    finder_freshness_note_frame(&g, 0, "id-1", 0, 50.0f, 100, NULL);
    CHECK(finder_freshness_classify(&g, 2000, true) == FINDER_PREVIEW_LIVE);
    CHECK(finder_freshness_classify(&g, 2600, true) == FINDER_PREVIEW_WAITING);
    /* Fresh USB traffic with only identical frames does not hide the stall:
     * past the bounded wait window it becomes STALLED. */
    finder_freshness_note_usb_rx(&g, 15001);
    finder_freshness_note_frame(&g, 15001, "id-1", 1, 50.0f, 15001, NULL);
    CHECK(finder_freshness_classify(&g, 15002, true) == FINDER_PREVIEW_STALLED);

    /* Static content with an advancing source identity stays live even when
     * the relay omits the identical JPEG (meta-only repeat).  Content digest
     * equality alone must not mark a source frame as stalled. */
    finder_freshness_init(&g);
    finder_freshness_note_usb_rx(&g, 1000);
    finder_freshness_note_frame(&g, 1000, "static-1", 0, 50.0f, 50, NULL);
    CHECK(finder_freshness_classify(&g, 1100, true) == FINDER_PREVIEW_LIVE);
    finder_freshness_note_usb_rx(&g, 1600);
    finder_freshness_note_frame(&g, 1600, "static-2", 1, 50.0f, 50, NULL);
    CHECK(finder_freshness_classify(&g, 1700, true) == FINDER_PREVIEW_LIVE);
    CHECK(g.last_new_frame_ms == 1600);
    CHECK(strcmp(g.frame_identity, "static-2") == 0);

    /* Test Camera 2-like stall: same source identity and meta-only repeats
     * never advance the new-frame clock; local fallback becomes STALLED. */
    finder_freshness_init(&g);
    finder_freshness_note_usb_rx(&g, 1000);
    finder_freshness_note_frame(&g, 1000, "stuck-1", 0, 50.0f, 50, NULL);
    finder_freshness_note_usb_rx(&g, 31000);
    finder_freshness_note_frame(&g, 31000, "stuck-1", 1, 50.0f, 30000, NULL);
    CHECK(g.last_new_frame_ms == 1000);
    CHECK(finder_freshness_classify(&g, 31001, true) == FINDER_PREVIEW_STALLED);

    /* Long exposure: normal waiting, not a false freeze. */
    finder_freshness_init(&g);
    finder_freshness_note_usb_rx(&g, 0);
    finder_freshness_note_frame(&g, 0, "exp2s", 0, 2000.0f, 0, NULL);
    CHECK(finder_freshness_classify(&g, 2900, true) == FINDER_PREVIEW_LIVE);
    CHECK(finder_freshness_classify(&g, 5900, true) == FINDER_PREVIEW_WAITING);
    CHECK(finder_freshness_classify(&g, 15000, true) == FINDER_PREVIEW_WAITING);
    CHECK(finder_freshness_classify(&g, 15001, true) == FINDER_PREVIEW_STALLED);
    /* 30 s exposure: live through its live window, waiting through 90 s. */
    finder_freshness_init(&g);
    finder_freshness_note_usb_rx(&g, 0);
    finder_freshness_note_frame(&g, 0, "exp30s", 0, 30000.0f, 0, NULL);
    CHECK(finder_freshness_classify(&g, 29000, true) == FINDER_PREVIEW_LIVE);
    CHECK(finder_freshness_classify(&g, 50000, true) == FINDER_PREVIEW_WAITING);
    CHECK(finder_freshness_classify(&g, 91000, true) == FINDER_PREVIEW_STALLED);

    /* Host-reported waiting for a long exposure overrides a stale local age. */
    finder_freshness_init(&g);
    finder_freshness_note_usb_rx(&g, 0);
    finder_freshness_note_frame(&g, 0, "exp2s", 0, 2000.0f, 0, "waiting");
    finder_freshness_note_usb_rx(&g, 2800);
    finder_freshness_note_frame(&g, 2800, "exp2s", 1, 2000.0f, 2800, "waiting");
    CHECK(finder_freshness_classify(&g, 3000, true) == FINDER_PREVIEW_WAITING);

    /* A genuinely different frame identity resets the new-frame clock. */
    finder_freshness_note_usb_rx(&g, 6000);
    finder_freshness_note_frame(&g, 6000, "exp2s-next", 0, 2000.0f, 100, "live");
    CHECK(finder_freshness_classify(&g, 6100, true) == FINDER_PREVIEW_LIVE);
    CHECK(g.last_new_frame_ms == 6000);
    CHECK(strcmp(g.frame_identity, "exp2s-next") == 0);

    /* USB interruption and recovery. */
    CHECK(finder_freshness_classify(&g, 6200, false) == FINDER_PREVIEW_UNKNOWN);
    finder_freshness_t h;
    finder_freshness_init(&h);
    finder_freshness_note_usb_rx(&h, 0);
    finder_freshness_note_frame(&h, 0, "recover-1", 0, 100.0f, 50, "live");
    CHECK(finder_freshness_classify(&h, 1000, true) == FINDER_PREVIEW_LIVE);
    CHECK(finder_freshness_classify(&h, 1000, false) == FINDER_PREVIEW_UNKNOWN);
    finder_freshness_note_usb_rx(&h, 2000);
    finder_freshness_note_frame(&h, 2000, "recover-2", 0, 100.0f, 50, "live");
    CHECK(finder_freshness_classify(&h, 2100, true) == FINDER_PREVIEW_LIVE);

    /* Missing frame identity with no host state: UNKNOWN, not fabricated. */
    finder_freshness_init(&g);
    finder_freshness_note_usb_rx(&g, 0);
    finder_freshness_note_frame(&g, 0, "", 0, 500.0f, -1, NULL);
    CHECK(finder_freshness_classify(&g, 500, true) == FINDER_PREVIEW_UNKNOWN);
    CHECK(!g.identity_known);

    /* No USB traffic at all for >15 s is link silence (UNKNOWN), even while
     * the stale paired flag is still set. */
    finder_freshness_init(&g);
    finder_freshness_note_usb_rx(&g, 1000);
    finder_freshness_note_frame(&g, 1000, "quiet", 0, 100.0f, 0, "live");
    CHECK(finder_freshness_classify(&g, 2000, true) == FINDER_PREVIEW_LIVE);
    CHECK(finder_freshness_classify(&g, 17000, true) == FINDER_PREVIEW_UNKNOWN);

    CHECK(strcmp(finder_freshness_name(FINDER_PREVIEW_LIVE), "live") == 0);
    CHECK(strcmp(finder_freshness_name(FINDER_PREVIEW_WAITING), "waiting") == 0);
    CHECK(strcmp(finder_freshness_name(FINDER_PREVIEW_STALLED), "stalled") == 0);
    CHECK(strcmp(finder_freshness_name(FINDER_PREVIEW_UNKNOWN), "unknown") == 0);

    if (failures == 0) {
        printf("finder_freshness: all checks passed\n");
        return 0;
    }
    printf("finder_freshness: %d failure(s)\n", failures);
    return 1;
}
