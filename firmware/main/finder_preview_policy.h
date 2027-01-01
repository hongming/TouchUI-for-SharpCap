/* Phase 14R5: preview session failure classification (pure C).
 *
 * Distinguishes a normal finite-session expiry (planned renewal), a lost or
 * not-active session (automatic recovery), and other real transport/status
 * failures.  Classification is read-only and never changes session ownership.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

typedef enum {
    FINDER_RENEW_NONE = 0,
    FINDER_RENEW_EXPIRED,
    FINDER_RENEW_LOST,
    FINDER_RENEW_OTHER
} finder_renew_kind_t;

/* 404/410 preview-frame replies are session-lifecycle replies; all other
 * statuses are transport/protocol failures. */
bool finder_preview_renewable_status(int status);

/* Classify a 404/410 reply body by its error code.  Missing/unknown codes map
 * to FINDER_RENEW_OTHER (never silently treated as a clean expiry). */
finder_renew_kind_t finder_preview_renew_kind(int status, const char *body);

const char *finder_preview_renew_kind_name(finder_renew_kind_t kind);

/* Renewal/restart visible pause accounting (monotonic microseconds).
 * pause_base_us is the last rendered frame before the renewal; the first
 * rendered frame afterwards ends the pause and recovery interval. */
typedef struct {
    bool pending;
    int64_t started_us;
    int64_t pause_base_us;
    uint32_t recoveries;
    int64_t pause_sum_us, pause_max_us;
    int64_t recover_sum_us, recover_max_us;
} finder_renew_timing_t;

void finder_renew_timing_init(finder_renew_timing_t *t);
void finder_renew_timing_begin(finder_renew_timing_t *t, int64_t now_us,
                               int64_t last_render_us);
/* Returns true and updates counters when a pending renewal completes. */
bool finder_renew_timing_rendered(finder_renew_timing_t *t, int64_t now_us);
