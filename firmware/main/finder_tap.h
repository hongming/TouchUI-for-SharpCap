/* TouchUI Finder — small single/double tap recognizer (pure C, host-testable).
 *
 * A single tap is deferred until the double-tap window (release-to-release
 * gap) expires so a double tap never first triggers the single-tap action.
 * The caller decides whether a press/release counts as a tap (press duration
 * and movement thresholds) and only feeds presses that started in the preview.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

typedef enum {
    FINDER_TAP_NONE = 0,
    FINDER_TAP_SINGLE,
    FINDER_TAP_DOUBLE,
} finder_tap_event_t;

typedef struct {
    uint32_t gap_ms;
    int dist_px;
    bool pending;            /* first tap released, waiting for double window */
    uint32_t first_release_ms;
    int first_x, first_y;
    bool second_active;      /* second press inside the window, waiting release */
} finder_tap_t;

void finder_tap_init(finder_tap_t *t, uint32_t gap_ms, int dist_px);
void finder_tap_reset(finder_tap_t *t);

/* New touch press in the preview. May return SINGLE if an earlier pending tap
 * had already expired; otherwise NONE. */
finder_tap_event_t finder_tap_press(finder_tap_t *t, uint32_t now_ms, int x, int y);

/* Touch release; is_tap is false for drags/long presses/pinch remnants. */
finder_tap_event_t finder_tap_release(finder_tap_t *t, uint32_t now_ms, int x, int y, bool is_tap);

/* Call periodically; touch_active=true while any finger is down. Emits SINGLE
 * once the double-tap window has passed with no second touch. */
finder_tap_event_t finder_tap_tick(finder_tap_t *t, uint32_t now_ms, bool touch_active);
