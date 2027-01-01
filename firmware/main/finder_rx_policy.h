/* R07 bounded continuous CDC receive policy (host-testable). */
#pragma once

#include <stdbool.h>
#include <stdint.h>

/* Keep the existing 512-byte CDC chunk size for the first experiment. */
#define FINDER_RX_CHUNK_BYTES 512u
/* After data arrives, keep reading while the burst budget allows it. */
#define FINDER_RX_BURST_MAX_BYTES 8192u
#define FINDER_RX_BURST_MAX_US 2000
/* No data: wait like the original loop.  After a burst: brief yield so the
 * UI, watchdog and other tasks still run (never a busy poll). */
#define FINDER_RX_IDLE_DELAY_MS 4u
#define FINDER_RX_BURST_YIELD_TICKS 1u

/* True only after a non-empty read when both byte and time budgets remain. */
bool finder_rx_budget_continue(uint32_t burst_bytes, uint32_t last_read_bytes,
                               int64_t elapsed_us, uint32_t max_bytes,
                               int64_t max_us);
