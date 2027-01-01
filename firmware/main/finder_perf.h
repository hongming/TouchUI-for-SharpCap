/* TouchUI Finder — bounded opt-in performance sampling helpers.
 *
 * Small, allocation-free ring buffers for aggregated timing diagnostics.
 * Used only when CONFIG_TOUCHUI_FINDER_PERF_DIAG is enabled; the default
 * build compiles no high-rate logging.  Durations are monotonic microseconds
 * from esp_timer_get_time() on the device (or any monotonic source in host
 * tests).  Never contains secrets or image data.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#define FINDER_PERF_RING_CAPACITY 64u

typedef struct {
    uint32_t samples[FINDER_PERF_RING_CAPACITY];
    uint16_t count;
    uint16_t next;
} finder_perf_ring_t;

void finder_perf_ring_reset(finder_perf_ring_t *ring);
void finder_perf_ring_add(finder_perf_ring_t *ring, uint32_t value_us);
uint16_t finder_perf_ring_count(const finder_perf_ring_t *ring);
/* Nearest-rank percentile (fraction in (0,1]); returns false when empty. */
bool finder_perf_ring_percentile(const finder_perf_ring_t *ring,
                                 float fraction, uint32_t *out_us);
uint32_t finder_perf_ring_max(const finder_perf_ring_t *ring);
