/* Preview freshness model (Phase 04, pure C).
 *
 * Keeps separate facts:
 *   - last_usb_rx_ms:   last valid USB payload of any kind
 *   - last_new_frame_ms: last time a genuinely different image frame arrived
 *   - exposure_ms:      actual camera exposure reported by the PC
 *   - host_state:       PC-computed live/waiting/stalled (when available)
 *
 * A long exposure is a normal WAITING state, never a frozen preview.  If the
 * frame identity is unavailable and the PC did not provide a state, the
 * result is UNKNOWN instead of inventing freshness or latency.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef enum {
    FINDER_PREVIEW_UNKNOWN = 0,
    FINDER_PREVIEW_LIVE,
    FINDER_PREVIEW_WAITING,
    FINDER_PREVIEW_STALLED,
} finder_preview_state_t;

#define FINDER_PREVIEW_ID_MAX 64
/* No USB traffic at all for this long (while paired) is reported as UNKNOWN
 * (link interruption), not as a frozen camera frame. */
#define FINDER_PREVIEW_USB_SILENCE_MS 15000

typedef struct {
    bool have_frame;
    bool identity_known;
    char frame_identity[FINDER_PREVIEW_ID_MAX];
    int64_t last_new_frame_ms;
    int64_t last_usb_rx_ms;
    bool exposure_known;
    float exposure_ms;
    bool host_state_known;
    finder_preview_state_t host_state;
    bool host_age_known;
    int64_t host_frame_age_ms; /* PC read-only metadata; not end-to-end latency */
} finder_freshness_t;

void finder_freshness_init(finder_freshness_t *f);
void finder_freshness_note_usb_rx(finder_freshness_t *f, int64_t now_ms);

/* Record one received preview frame.  frame_identity is the source timestamp
 * (X-Frame-End-Utc); reused is 1 when the PC re-sent a cached render without a
 * new acquisition.  exposure_ms < 0 means unknown; host_state may be NULL. */
void finder_freshness_note_frame(finder_freshness_t *f, int64_t now_ms,
                                 const char *frame_identity, int reused,
                                 float exposure_ms, int64_t frame_age_ms,
                                 const char *host_state);

finder_preview_state_t finder_freshness_classify(const finder_freshness_t *f,
                                                 int64_t now_ms,
                                                 bool link_paired);

const char *finder_freshness_name(finder_preview_state_t state);
