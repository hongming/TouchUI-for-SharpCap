#include "finder_preview_policy.h"

#include <string.h>

bool finder_preview_renewable_status(int status)
{
    return status == 404 || status == 410;
}

static bool body_has(const char *body, const char *needle)
{
    return body != NULL && needle != NULL && strstr(body, needle) != NULL;
}

finder_renew_kind_t finder_preview_renew_kind(int status, const char *body)
{
    if (!finder_preview_renewable_status(status)) {
        return FINDER_RENEW_NONE;
    }
    if (body_has(body, "preview_session_expired") ||
        body_has(body, "preview_session_exhausted")) {
        return FINDER_RENEW_EXPIRED;
    }
    if (body_has(body, "session_not_found") ||
        body_has(body, "preview_not_active")) {
        return FINDER_RENEW_LOST;
    }
    return FINDER_RENEW_OTHER;
}

const char *finder_preview_renew_kind_name(finder_renew_kind_t kind)
{
    switch (kind) {
    case FINDER_RENEW_EXPIRED:
        return "expired";
    case FINDER_RENEW_LOST:
        return "lost";
    case FINDER_RENEW_OTHER:
        return "other";
    case FINDER_RENEW_NONE:
    default:
        return "none";
    }
}

void finder_renew_timing_init(finder_renew_timing_t *t)
{
    if (t != NULL) {
        memset(t, 0, sizeof(*t));
    }
}

void finder_renew_timing_begin(finder_renew_timing_t *t, int64_t now_us,
                               int64_t last_render_us)
{
    if (t == NULL) {
        return;
    }
    if (!t->pending) {
        t->started_us = now_us;
        t->pause_base_us = last_render_us;
    }
    t->pending = true;
}

bool finder_renew_timing_rendered(finder_renew_timing_t *t, int64_t now_us)
{
    if (t == NULL || !t->pending) {
        return false;
    }
    if (t->pause_base_us > 0 && now_us >= t->pause_base_us) {
        int64_t pause = now_us - t->pause_base_us;
        t->pause_sum_us += pause;
        if (pause > t->pause_max_us) {
            t->pause_max_us = pause;
        }
    }
    if (t->started_us > 0 && now_us >= t->started_us) {
        int64_t recover = now_us - t->started_us;
        t->recover_sum_us += recover;
        if (recover > t->recover_max_us) {
            t->recover_max_us = recover;
        }
    }
    t->recoveries++;
    t->pending = false;
    return true;
}
