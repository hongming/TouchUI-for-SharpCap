/* Host-side model comparison for R07: original 512 B + 4 ms loop vs bounded
 * continuous receive.  Synthetic timing only; no hardware claim. */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include "finder_rx_policy.h"

typedef struct {
    int64_t now_us;
    int reads;
    int64_t first_byte_us;
    int64_t last_byte_us;
} sim_t;

static void sim_check_policy(void)
{
    assert(FINDER_RX_CHUNK_BYTES == 512u);
    assert(FINDER_RX_BURST_MAX_BYTES >= FINDER_RX_CHUNK_BYTES);
    assert(FINDER_RX_BURST_MAX_US > 0);
    assert(FINDER_RX_IDLE_DELAY_MS > 0);
    assert(FINDER_RX_BURST_YIELD_TICKS > 0);
    assert(!finder_rx_budget_continue(0, 0, 0, FINDER_RX_BURST_MAX_BYTES,
                                      FINDER_RX_BURST_MAX_US));
    assert(finder_rx_budget_continue(512, 512, 100, FINDER_RX_BURST_MAX_BYTES,
                                     FINDER_RX_BURST_MAX_US));
    assert(!finder_rx_budget_continue(FINDER_RX_BURST_MAX_BYTES, 512, 100,
                                      FINDER_RX_BURST_MAX_BYTES,
                                      FINDER_RX_BURST_MAX_US));
    assert(!finder_rx_budget_continue(512, 512, FINDER_RX_BURST_MAX_US,
                                      FINDER_RX_BURST_MAX_BYTES,
                                      FINDER_RX_BURST_MAX_US));
}

/* Model an 8 KiB frame delivered as 512 B CDC chunks with 150 us read cost.
 * Original loop: one read, then 4 ms producer delay (include read cost). */
static sim_t sim_original(uint32_t frame_bytes)
{
    sim_t s = {0, 0, -1, -1};
    uint32_t left = frame_bytes;
    while (left > 0) {
        uint32_t n = left > FINDER_RX_CHUNK_BYTES ? FINDER_RX_CHUNK_BYTES : left;
        s.reads++;
        if (s.first_byte_us < 0) s.first_byte_us = s.now_us;
        s.now_us += 150;
        left -= n;
        s.last_byte_us = s.now_us;
        if (left > 0) s.now_us += (int64_t)FINDER_RX_IDLE_DELAY_MS * 1000;
    }
    return s;
}

/* Bounded continuous: keep reading chunks within byte/time budget, then one
 * 1-tick yield before the next burst. */
static sim_t sim_bounded(uint32_t frame_bytes)
{
    sim_t s = {0, 0, -1, -1};
    uint32_t left = frame_bytes;
    while (left > 0) {
        uint32_t burst_bytes = 0;
        int64_t burst_start = s.now_us;
        for (;;) {
            if (left == 0) break;
            uint32_t n = left > FINDER_RX_CHUNK_BYTES ? FINDER_RX_CHUNK_BYTES : left;
            s.reads++;
            if (s.first_byte_us < 0) s.first_byte_us = s.now_us;
            s.now_us += 150;
            left -= n;
            s.last_byte_us = s.now_us;
            burst_bytes += n;
            if (!finder_rx_budget_continue(burst_bytes, n,
                                           s.now_us - burst_start,
                                           FINDER_RX_BURST_MAX_BYTES,
                                           FINDER_RX_BURST_MAX_US)) {
                break;
            }
        }
        if (left > 0) {
            s.now_us += (int64_t)FINDER_RX_BURST_YIELD_TICKS * 1000;
        }
    }
    return s;
}

int main(void)
{
    sim_check_policy();
    const uint32_t sizes[] = {512u, 2048u, 8192u, 65536u};
    for (size_t i = 0; i < sizeof(sizes) / sizeof(sizes[0]); i++) {
        sim_t a = sim_original(sizes[i]);
        sim_t b = sim_bounded(sizes[i]);
        int64_t tail_a = a.last_byte_us - a.first_byte_us;
        int64_t tail_b = b.last_byte_us - b.first_byte_us;
        printf("frame=%u original_tail=%lldus bounded_tail=%lldus "
               "reads=%d/%d\n", (unsigned)sizes[i],
               (long long)tail_a, (long long)tail_b, a.reads, b.reads);
        assert(tail_b <= tail_a);
        assert(b.reads == a.reads);
    }
    /* Idle check: with no data both loops use the 4 ms idle wait, so the
     * bounded loop cannot turn empty reads into a busy poll. */
    assert(FINDER_RX_IDLE_DELAY_MS == 4u);
    assert(FINDER_RX_BURST_YIELD_TICKS == 1u);
    printf("finder_rx_policy: all checks passed\n");
    return 0;
}
