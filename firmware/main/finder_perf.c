#include "finder_perf.h"

#include <string.h>

void finder_perf_ring_reset(finder_perf_ring_t *ring)
{
    if (ring == NULL) {
        return;
    }
    memset(ring, 0, sizeof(*ring));
}

void finder_perf_ring_add(finder_perf_ring_t *ring, uint32_t value_us)
{
    if (ring == NULL) {
        return;
    }
    ring->samples[ring->next] = value_us;
    ring->next = (uint16_t)((ring->next + 1u) % FINDER_PERF_RING_CAPACITY);
    if (ring->count < FINDER_PERF_RING_CAPACITY) {
        ring->count++;
    }
}

uint16_t finder_perf_ring_count(const finder_perf_ring_t *ring)
{
    return ring == NULL ? 0u : ring->count;
}

bool finder_perf_ring_percentile(const finder_perf_ring_t *ring,
                                 float fraction, uint32_t *out_us)
{
    if (ring == NULL || out_us == NULL || ring->count == 0u) {
        return false;
    }
    uint32_t values[FINDER_PERF_RING_CAPACITY];
    uint16_t n = ring->count;
    memcpy(values, ring->samples, (size_t)n * sizeof(values[0]));
    /* Insertion sort: at most 64 entries, rare (only at 5 s report time). */
    for (uint16_t i = 1; i < n; i++) {
        uint32_t key = values[i];
        int j = (int)i - 1;
        while (j >= 0 && values[j] > key) {
            values[j + 1] = values[j];
            j--;
        }
        values[j + 1] = key;
    }
    float f = fraction;
    if (!(f > 0.0f)) {
        f = 0.0f;
    }
    if (f > 1.0f) {
        f = 1.0f;
    }
    /* Nearest-rank: ceil(f * n), clamped to [1, n]. */
    float scaled = f * (float)n;
    uint32_t rank = (uint32_t)scaled;
    if ((float)rank < scaled) {
        rank++;
    }
    if (rank < 1u) {
        rank = 1u;
    }
    if (rank > (uint32_t)n) {
        rank = (uint32_t)n;
    }
    *out_us = values[rank - 1u];
    return true;
}

uint32_t finder_perf_ring_max(const finder_perf_ring_t *ring)
{
    if (ring == NULL || ring->count == 0u) {
        return 0u;
    }
    uint32_t best = 0u;
    for (uint16_t i = 0; i < ring->count; i++) {
        if (ring->samples[i] > best) {
            best = ring->samples[i];
        }
    }
    return best;
}
