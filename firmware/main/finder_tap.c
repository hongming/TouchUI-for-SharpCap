#include "finder_tap.h"

#include <stddef.h>

static bool is_near(const finder_tap_t *t, int x, int y)
{
    int dx = x - t->first_x;
    int dy = y - t->first_y;
    return (dx * dx + dy * dy) <= (t->dist_px * t->dist_px);
}

void finder_tap_init(finder_tap_t *t, uint32_t gap_ms, int dist_px)
{
    if (t == NULL) {
        return;
    }
    t->gap_ms = gap_ms;
    t->dist_px = dist_px;
    finder_tap_reset(t);
}

void finder_tap_reset(finder_tap_t *t)
{
    if (t == NULL) {
        return;
    }
    t->pending = false;
    t->first_release_ms = 0;
    t->first_x = 0;
    t->first_y = 0;
    t->second_active = false;
}

finder_tap_event_t finder_tap_press(finder_tap_t *t, uint32_t now_ms, int x, int y)
{
    if (t == NULL) {
        return FINDER_TAP_NONE;
    }
    if (t->second_active) {
        return FINDER_TAP_NONE;
    }
    if (!t->pending) {
        return FINDER_TAP_NONE;
    }
    uint32_t elapsed = now_ms - t->first_release_ms;
    if (elapsed <= t->gap_ms && is_near(t, x, y)) {
        /* Second press inside the double-tap window: hold the pending single
         * until this touch resolves. */
        t->pending = false;
        t->second_active = true;
        return FINDER_TAP_NONE;
    }
    if (elapsed > t->gap_ms) {
        t->pending = false;
        return FINDER_TAP_SINGLE;
    }
    /* Inside the window but far away: leave the pending single in place. */
    return FINDER_TAP_NONE;
}

finder_tap_event_t finder_tap_release(finder_tap_t *t, uint32_t now_ms, int x, int y, bool is_tap)
{
    if (t == NULL) {
        return FINDER_TAP_NONE;
    }
    if (t->second_active) {
        t->second_active = false;
        bool ok = is_tap && is_near(t, x, y) &&
                  (uint32_t)(now_ms - t->first_release_ms) <= t->gap_ms;
        if (ok) {
            return FINDER_TAP_DOUBLE;
        }
        if (is_tap) {
            /* Too slow / too far: this second tap becomes a fresh single. */
            t->pending = true;
            t->first_release_ms = now_ms;
            t->first_x = x;
            t->first_y = y;
        }
        return FINDER_TAP_NONE;
    }
    if (is_tap) {
        if (t->pending) {
            /* An older single was still waiting (e.g. a far press); flush it
             * once the window passed rather than overwriting it. */
            if ((uint32_t)(now_ms - t->first_release_ms) > t->gap_ms) {
                t->pending = false;
                return FINDER_TAP_SINGLE;
            }
            return FINDER_TAP_NONE;
        }
        t->pending = true;
        t->first_release_ms = now_ms;
        t->first_x = x;
        t->first_y = y;
    }
    return FINDER_TAP_NONE;
}

finder_tap_event_t finder_tap_tick(finder_tap_t *t, uint32_t now_ms, bool touch_active)
{
    if (t == NULL || !t->pending || t->second_active || touch_active) {
        return FINDER_TAP_NONE;
    }
    if ((uint32_t)(now_ms - t->first_release_ms) >= t->gap_ms) {
        t->pending = false;
        return FINDER_TAP_SINGLE;
    }
    return FINDER_TAP_NONE;
}
