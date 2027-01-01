/* R07 bounded continuous CDC receive policy. */
#include "finder_rx_policy.h"

bool finder_rx_budget_continue(uint32_t burst_bytes, uint32_t last_read_bytes,
                               int64_t elapsed_us, uint32_t max_bytes,
                               int64_t max_us)
{
    if (last_read_bytes == 0u) {
        return false;   /* idle: wait instead of busy polling */
    }
    if (burst_bytes >= max_bytes) {
        return false;
    }
    if (elapsed_us < 0) {
        elapsed_us = 0;
    }
    if (elapsed_us >= max_us) {
        return false;
    }
    return true;
}
