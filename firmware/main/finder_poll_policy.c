#include "finder_poll_policy.h"

bool finder_poll_due_ms(int64_t last_ms, int64_t now_ms, int64_t interval_ms,
                        bool forced)
{
    if (forced || last_ms <= 0 || now_ms < last_ms) {
        return true;
    }
    if (interval_ms <= 0) {
        return false;
    }
    return (now_ms - last_ms) >= interval_ms;
}

bool finder_poll_validity_due(int64_t last_validity_ms, int64_t last_overlay_ok_ms,
                              int64_t now_ms, int64_t interval_ms)
{
    int64_t last = last_validity_ms;
    if (last_overlay_ok_ms > last) {
        last = last_overlay_ok_ms;
    }
    return finder_poll_due_ms(last, now_ms, interval_ms, false);
}
