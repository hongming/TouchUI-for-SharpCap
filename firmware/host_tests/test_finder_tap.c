/* Host unit tests for the single/double tap recognizer. */
#include "finder_tap.h"

#include <stdio.h>

static int failures = 0;
#define CHECK(cond) do { \
    if (!(cond)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); failures++; } \
} while (0)

int main(void)
{
    finder_tap_t t;
    finder_tap_init(&t, 350, 60);

    /* Single tap fires only after the double-tap window expires. */
    CHECK(finder_tap_press(&t, 100, 200, 300) == FINDER_TAP_NONE);
    CHECK(finder_tap_release(&t, 140, 200, 300, true) == FINDER_TAP_NONE);
    CHECK(finder_tap_tick(&t, 400, false) == FINDER_TAP_NONE);
    CHECK(finder_tap_tick(&t, 489, false) == FINDER_TAP_NONE);
    CHECK(finder_tap_tick(&t, 490, false) == FINDER_TAP_SINGLE);
    CHECK(finder_tap_tick(&t, 600, false) == FINDER_TAP_NONE);

    /* Double tap: second press inside window suppresses single, release
     * within release-to-release gap produces DOUBLE and never SINGLE. */
    finder_tap_reset(&t);
    CHECK(finder_tap_release(&t, 100, 200, 300, true) == FINDER_TAP_NONE);
    CHECK(finder_tap_press(&t, 250, 205, 304) == FINDER_TAP_NONE);
    CHECK(finder_tap_tick(&t, 460, true) == FINDER_TAP_NONE); /* held past window: suppressed */
    CHECK(finder_tap_release(&t, 400, 205, 304, true) == FINDER_TAP_DOUBLE);
    CHECK(finder_tap_tick(&t, 1000, false) == FINDER_TAP_NONE);

    /* Slow second release (>350 ms gap): not double; becomes a single. */
    finder_tap_reset(&t);
    CHECK(finder_tap_release(&t, 100, 200, 300, true) == FINDER_TAP_NONE);
    CHECK(finder_tap_press(&t, 300, 200, 300) == FINDER_TAP_NONE);
    CHECK(finder_tap_release(&t, 500, 200, 300, true) == FINDER_TAP_NONE);
    CHECK(finder_tap_tick(&t, 800, false) == FINDER_TAP_NONE);
    CHECK(finder_tap_tick(&t, 850, false) == FINDER_TAP_SINGLE);

    /* Far second press/tap is not a double. */
    finder_tap_reset(&t);
    CHECK(finder_tap_release(&t, 100, 100, 100, true) == FINDER_TAP_NONE);
    CHECK(finder_tap_press(&t, 200, 400, 400) == FINDER_TAP_NONE);
    CHECK(finder_tap_release(&t, 220, 400, 400, true) == FINDER_TAP_NONE);
    CHECK(finder_tap_tick(&t, 460, false) == FINDER_TAP_SINGLE);

    /* Drag/hold release is not a tap; no pending single. */
    finder_tap_reset(&t);
    CHECK(finder_tap_release(&t, 100, 100, 100, false) == FINDER_TAP_NONE);
    CHECK(finder_tap_tick(&t, 1000, false) == FINDER_TAP_NONE);

    /* Second press followed by a drag cancels the pending single. */
    finder_tap_reset(&t);
    CHECK(finder_tap_release(&t, 100, 100, 100, true) == FINDER_TAP_NONE);
    CHECK(finder_tap_press(&t, 200, 100, 100) == FINDER_TAP_NONE);
    CHECK(finder_tap_release(&t, 260, 100, 100, false) == FINDER_TAP_NONE);
    CHECK(finder_tap_tick(&t, 1000, false) == FINDER_TAP_NONE);

    /* Expired pending single is emitted on the next press. */
    finder_tap_reset(&t);
    CHECK(finder_tap_release(&t, 100, 100, 100, true) == FINDER_TAP_NONE);
    CHECK(finder_tap_press(&t, 600, 100, 100) == FINDER_TAP_SINGLE);

    /* touch_active delays the single until all fingers lift. */
    finder_tap_reset(&t);
    CHECK(finder_tap_release(&t, 100, 100, 100, true) == FINDER_TAP_NONE);
    CHECK(finder_tap_tick(&t, 500, true) == FINDER_TAP_NONE);
    CHECK(finder_tap_tick(&t, 520, false) == FINDER_TAP_SINGLE);

    if (failures == 0) {
        printf("finder_tap: all checks passed\n");
        return 0;
    }
    printf("finder_tap: %d failure(s)\n", failures);
    return 1;
}
