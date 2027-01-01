#include "finder_validity.h"

#include <stddef.h>

void finder_validity_evaluate(uint8_t host_state, bool age_known,
                              float age_s, int64_t age_anchor_ms,
                              int64_t now_ms, int64_t last_host_ok_ms,
                              int64_t ttl_ms, int64_t host_grace_ms,
                              finder_validity_result_t *out)
{
    if (out == NULL) {
        return;
    }
    out->state = host_state;
    out->reason = NULL;
    out->expired = false;
    if (host_state != (uint8_t)FINDER_VALIDITY_FRESH) {
        return;
    }
    if (!age_known || age_s != age_s || age_s < 0.0f) {
        out->state = (uint8_t)FINDER_VALIDITY_STALE;
        out->reason = "validity_age_unknown";
        out->expired = true;
        return;
    }
    int64_t elapsed = now_ms - age_anchor_ms;
    if (elapsed < 0) {
        elapsed = 0;
    }
    double age_ms = (double)age_s * 1000.0 + (double)elapsed;
    if (ttl_ms > 0 && age_ms >= (double)ttl_ms) {
        out->state = (uint8_t)FINDER_VALIDITY_STALE;
        out->reason = "validity_timeout";
        out->expired = true;
        return;
    }
    if (host_grace_ms > 0 &&
        (last_host_ok_ms <= 0 || now_ms < last_host_ok_ms ||
         (now_ms - last_host_ok_ms) >= host_grace_ms)) {
        out->state = (uint8_t)FINDER_VALIDITY_STALE;
        out->reason = "host_validation_unavailable";
        out->expired = true;
    }
}
