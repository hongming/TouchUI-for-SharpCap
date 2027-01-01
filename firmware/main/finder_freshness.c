#include "finder_freshness.h"

#include <math.h>
#include <string.h>

void finder_freshness_init(finder_freshness_t *f)
{
    if (f == NULL) {
        return;
    }
    memset(f, 0, sizeof(*f));
    f->exposure_ms = 0.0f;
}

void finder_freshness_note_usb_rx(finder_freshness_t *f, int64_t now_ms)
{
    if (f == NULL) {
        return;
    }
    f->last_usb_rx_ms = now_ms;
}

static bool parse_host_state(const char *text, finder_preview_state_t *out)
{
    if (text == NULL) {
        return false;
    }
    if (strcmp(text, "live") == 0) {
        *out = FINDER_PREVIEW_LIVE;
        return true;
    }
    if (strcmp(text, "waiting") == 0) {
        *out = FINDER_PREVIEW_WAITING;
        return true;
    }
    if (strcmp(text, "stalled") == 0) {
        *out = FINDER_PREVIEW_STALLED;
        return true;
    }
    if (strcmp(text, "unknown") == 0) {
        *out = FINDER_PREVIEW_UNKNOWN;
        return true;
    }
    return false;
}

void finder_freshness_note_frame(finder_freshness_t *f, int64_t now_ms,
                                 const char *frame_identity, int reused,
                                 float exposure_ms, int64_t frame_age_ms,
                                 const char *host_state)
{
    if (f == NULL) {
        return;
    }
    (void)reused; /* identity decides newness when present */
    if (frame_identity != NULL && frame_identity[0] != '\0') {
        if (!f->have_frame || !f->identity_known ||
            strcmp(f->frame_identity, frame_identity) != 0) {
            strncpy(f->frame_identity, frame_identity, FINDER_PREVIEW_ID_MAX - 1);
            f->frame_identity[FINDER_PREVIEW_ID_MAX - 1] = '\0';
            f->last_new_frame_ms = now_ms;
        }
        f->have_frame = true;
        f->identity_known = true;
    } else {
        /* A frame arrived without a source identity: do not claim the frame
         * is fresh from timing alone; fall back to host state or UNKNOWN. */
        if (!f->have_frame) {
            f->last_new_frame_ms = now_ms;
        }
        f->have_frame = true;
        f->identity_known = false;
    }
    if (exposure_ms >= 0.0f && isfinite(exposure_ms)) {
        f->exposure_known = true;
        f->exposure_ms = exposure_ms;
    } else {
        f->exposure_known = false;
        f->exposure_ms = 0.0f;
    }
    if (frame_age_ms >= 0) {
        f->host_age_known = true;
        f->host_frame_age_ms = frame_age_ms;
    } else {
        f->host_age_known = false;
        f->host_frame_age_ms = 0;
    }
    finder_preview_state_t parsed;
    if (parse_host_state(host_state, &parsed)) {
        f->host_state_known = true;
        f->host_state = parsed;
    } else {
        f->host_state_known = false;
        f->host_state = FINDER_PREVIEW_UNKNOWN;
    }
}

finder_preview_state_t finder_freshness_classify(const finder_freshness_t *f,
                                                 int64_t now_ms,
                                                 bool link_paired)
{
    if (f == NULL) {
        return FINDER_PREVIEW_UNKNOWN;
    }
    if (!link_paired) {
        /* USB interruption: cannot observe freshness; do not claim frozen. */
        return FINDER_PREVIEW_UNKNOWN;
    }
    if (f->last_usb_rx_ms > 0 &&
        (now_ms - f->last_usb_rx_ms) > FINDER_PREVIEW_USB_SILENCE_MS) {
        /* No USB traffic at all: link/lifecycle unknown, not a camera stall. */
        return FINDER_PREVIEW_UNKNOWN;
    }
    if (f->host_state_known) {
        return f->host_state;
    }
    if (!f->have_frame || !f->identity_known) {
        return FINDER_PREVIEW_UNKNOWN;
    }
    int64_t age_ms = now_ms - f->last_new_frame_ms;
    if (age_ms < 0) {
        age_ms = 0;
    }
    float live_limit = 2500.0f;
    float wait_limit = 30000.0f;
    if (f->exposure_known && f->exposure_ms > 0.0f) {
        live_limit = f->exposure_ms * 1.5f;
        if (live_limit < 2500.0f) live_limit = 2500.0f;
        wait_limit = f->exposure_ms * 3.0f;
        if (wait_limit < 15000.0f) wait_limit = 15000.0f;
        if (wait_limit > 120000.0f) wait_limit = 120000.0f;
    }
    float age = (float)age_ms;
    if (age <= live_limit) {
        return FINDER_PREVIEW_LIVE;
    }
    if (age <= wait_limit) {
        return FINDER_PREVIEW_WAITING;
    }
    return FINDER_PREVIEW_STALLED;
}

const char *finder_freshness_name(finder_preview_state_t state)
{
    switch (state) {
    case FINDER_PREVIEW_LIVE: return "live";
    case FINDER_PREVIEW_WAITING: return "waiting";
    case FINDER_PREVIEW_STALLED: return "stalled";
    default: return "unknown";
    }
}
