#include "finder_diag.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

/* ---- small helpers ------------------------------------------------------- */

static void copy_text(char *dst, size_t cap, const char *src)
{
    if (dst == NULL || cap == 0) {
        return;
    }
    if (src == NULL) {
        dst[0] = '\0';
        return;
    }
    snprintf(dst, cap, "%s", src);
}

static bool text_eq(const char *a, const char *b)
{
    return a != NULL && b != NULL && strcmp(a, b) == 0;
}

static int64_t age_since(int64_t now_ms, int64_t then_ms)
{
    if (then_ms <= 0 || now_ms < then_ms) {
        return 0;
    }
    return now_ms - then_ms;
}

/* ---- message priority ---------------------------------------------------- */

bool finder_msg_should_replace(uint8_t current_prio, uint8_t new_prio)
{
    if (new_prio == FINDER_MSG_PRIO_NONE) {
        return false;
    }
    return current_prio == FINDER_MSG_PRIO_NONE || new_prio >= current_prio;
}

bool finder_msg_should_clear(uint8_t current_prio, uint8_t max_prio)
{
    return current_prio != FINDER_MSG_PRIO_NONE && current_prio <= max_prio;
}

/* ---- host snapshot ------------------------------------------------------- */

void finder_diag_host_clear(finder_diag_host_t *host)
{
    if (host != NULL) {
        memset(host, 0, sizeof(*host));
    }
}

bool finder_diag_host_apply(finder_diag_host_t *host,
                            const finder_diag_host_t *incoming)
{
    if (host == NULL || incoming == NULL || incoming->protocol_version < 1u) {
        return false;
    }
    bool new_epoch = !host->valid ||
                     host->transport_epoch != incoming->transport_epoch ||
                     host->protocol_version != incoming->protocol_version;
    if (new_epoch) {
        /* A new transport epoch (USB reconnect / relay restart) must never
         * inherit stale downstream fields from the previous link session. */
        finder_diag_host_clear(host);
    }
    host->valid = true;
    host->protocol_version = incoming->protocol_version;
    host->transport_epoch = incoming->transport_epoch;
    host->received_ms = incoming->received_ms;
    copy_text(host->relay_status, sizeof(host->relay_status), incoming->relay_status);
    copy_text(host->gateway_status, sizeof(host->gateway_status), incoming->gateway_status);
    copy_text(host->gateway_build, sizeof(host->gateway_build), incoming->gateway_build);
    copy_text(host->sharpcap_status, sizeof(host->sharpcap_status), incoming->sharpcap_status);
    copy_text(host->adapter_status, sizeof(host->adapter_status), incoming->adapter_status);
    copy_text(host->adapter_build, sizeof(host->adapter_build), incoming->adapter_build);
    copy_text(host->camera_status, sizeof(host->camera_status), incoming->camera_status);
    copy_text(host->camera_name, sizeof(host->camera_name), incoming->camera_name);
    copy_text(host->preview_status, sizeof(host->preview_status), incoming->preview_status);
    host->has_last_frame_age = incoming->has_last_frame_age;
    host->last_frame_age_ms = incoming->has_last_frame_age ? incoming->last_frame_age_ms : 0;
    copy_text(host->last_error_category, sizeof(host->last_error_category),
              incoming->last_error_category);
    return new_epoch;
}

bool finder_diag_host_fresh(const finder_diag_host_t *host, int64_t now_ms)
{
    if (host == NULL || !host->valid || host->protocol_version < 1u ||
        host->received_ms <= 0 || now_ms < host->received_ms) {
        return false;
    }
    return (now_ms - host->received_ms) <= FINDER_DIAG_HOST_STALE_MS;
}

/* ---- preview health ------------------------------------------------------ */

static void push_stamp(int64_t *stamps, int *head, int *count, int64_t ts)
{
    stamps[*head] = ts;
    *head = (*head + 1) % FINDER_DIAG_PV_HISTORY;
    if (*count < FINDER_DIAG_PV_HISTORY) {
        (*count)++;
    }
}

static int window_count(const int64_t *stamps, int count, int64_t now_ms,
                        int64_t window_ms)
{
    int64_t start = now_ms - window_ms;
    int n = 0;
    for (int i = 0; i < count; i++) {
        if (stamps[i] >= start && stamps[i] <= now_ms) {
            n++;
        }
    }
    return n;
}

static float window_rate(const int64_t *stamps, int count, int64_t now_ms,
                         int64_t first_ms)
{
    int n = window_count(stamps, count, now_ms, FINDER_DIAG_PV_WINDOW_MS);
    int64_t span = FINDER_DIAG_PV_WINDOW_MS;
    if (first_ms > 0 && now_ms >= first_ms &&
        (now_ms - first_ms) < FINDER_DIAG_PV_WINDOW_MS) {
        span = now_ms - first_ms;
        if (span < 1000) {
            span = 1000;
        }
    }
    return (float)n * 1000.0f / (float)span;
}

void finder_pv_init(finder_preview_health_t *p)
{
    if (p != NULL) {
        memset(p, 0, sizeof(*p));
    }
}

void finder_pv_reset(finder_preview_health_t *p)
{
    if (p == NULL) {
        return;
    }
    uint32_t dec = p->decode_errors;
    uint32_t tr = p->transport_errors;
    memset(p, 0, sizeof(*p));
    p->decode_errors = dec;
    p->transport_errors = tr;
}

void finder_pv_note_session_start(finder_preview_health_t *p, int64_t now_ms,
                                  bool restoring)
{
    if (p == NULL) {
        return;
    }
    p->session_active = true;
    p->restoring = restoring;
    p->have_session_frame = false;
    p->session_start_ms = now_ms;
    p->first_sample_ms = now_ms;
    p->update_head = p->update_count = 0;
    p->source_head = p->source_count = 0;
    p->have_source_identity = false;
    p->source_id[0] = '\0';
    p->have_update = false;
    p->have_jpeg = false;
    p->jpeg_frames = 0;
    p->rendered_frames = 0;
    p->meta_only_frames = 0;
    p->source_changes = 0;
    p->last_jpeg_ms = 0;
    p->last_render_ms = 0;
    p->last_new_source_ms = 0;
    p->candidate_state = 0;
    p->published_state = FINDER_PVSTATE_UNKNOWN;
    p->published_since_ms = now_ms;
}

void finder_pv_note_session_end(finder_preview_health_t *p, int64_t now_ms)
{
    (void)now_ms;
    if (p == NULL) {
        return;
    }
    p->session_active = false;
    p->restoring = true;
    p->have_session_frame = false;
    p->candidate_state = 0;
    p->published_state = FINDER_PVSTATE_UNKNOWN;
}

void finder_pv_note_update(finder_preview_health_t *p, int64_t now_ms,
                           const char *source_id, float exposure_ms,
                           const char *host_state, bool jpeg_present,
                           bool rendered)
{
    if (p == NULL) {
        return;
    }
    if (!p->session_active) {
        p->session_active = true;
        p->session_start_ms = now_ms;
    }
    if (p->first_sample_ms == 0) {
        p->first_sample_ms = now_ms;
    }
    p->have_session_frame = true;
    p->restoring = false;
    p->have_update = true;
    p->last_update_ms = now_ms;
    push_stamp(p->update_stamps, &p->update_head, &p->update_count, now_ms);
    if (jpeg_present) {
        p->have_jpeg = true;
        p->last_jpeg_ms = now_ms;
        p->jpeg_frames++;
    } else {
        p->meta_only_frames++;
    }
    if (rendered) {
        p->rendered_frames++;
        p->last_render_ms = now_ms;
    }
    if (source_id != NULL && source_id[0] != '\0') {
        bool is_new = !p->have_source_identity ||
                      strcmp(p->source_id, source_id) != 0;
        if (is_new) {
            copy_text(p->source_id, sizeof(p->source_id), source_id);
            p->have_source_identity = true;
            p->last_new_source_ms = now_ms;
            p->source_changes++;
            push_stamp(p->source_stamps, &p->source_head, &p->source_count, now_ms);
        }
    }
    if (exposure_ms >= 0.0f && isfinite(exposure_ms)) {
        p->exposure_known = true;
        p->exposure_ms = exposure_ms;
    } else {
        p->exposure_known = false;
        p->exposure_ms = 0.0f;
    }
    if (host_state != NULL && host_state[0] != '\0' &&
        (text_eq(host_state, "live") || text_eq(host_state, "waiting") ||
         text_eq(host_state, "stalled") || text_eq(host_state, "unknown"))) {
        p->host_state_known = true;
        copy_text(p->host_state, sizeof(p->host_state), host_state);
    } else {
        p->host_state_known = false;
        p->host_state[0] = '\0';
    }
}

void finder_pv_note_frame(finder_preview_health_t *p, int64_t now_ms,
                          const char *source_id, float exposure_ms,
                          const char *host_state)
{
    finder_pv_note_update(p, now_ms, source_id, exposure_ms, host_state,
                          true, true);
}

void finder_pv_note_decode_error(finder_preview_health_t *p, int64_t now_ms)
{
    (void)now_ms;
    if (p != NULL) {
        p->decode_errors++;
    }
}

void finder_pv_note_transport_error(finder_preview_health_t *p, int64_t now_ms)
{
    (void)now_ms;
    if (p != NULL) {
        p->transport_errors++;
    }
}

void finder_pv_note_resume(finder_preview_health_t *p, int64_t now_ms,
                           bool restoring)
{
    if (p == NULL) {
        return;
    }
    if (p->session_active) {
        /* The session stays valid; only local freshness restarts so a long
         * pause (settings page, screen off) is never reported as frozen. */
        p->have_session_frame = false;
        p->have_update = false;
        p->have_source_identity = false;
        p->source_id[0] = '\0';
        p->last_new_source_ms = 0;
        p->update_head = p->update_count = 0;
        p->source_head = p->source_count = 0;
        p->first_sample_ms = now_ms;
        p->restoring = restoring;
    }
    p->candidate_state = 0;
    p->published_state = FINDER_PVSTATE_UNKNOWN;
    p->published_since_ms = now_ms;
}

static int state_severity(uint8_t state)
{
    switch (state) {
    case FINDER_PVSTATE_LIVE: return 0;
    case FINDER_PVSTATE_WAITING: return 1;
    case FINDER_PVSTATE_DELAYED: return 2;
    case FINDER_PVSTATE_FROZEN: return 3;
    default: return -1;
    }
}

static uint8_t stabilize_state(finder_preview_health_t *p, uint8_t raw,
                               int64_t now_ms)
{
    if (state_severity(raw) < 0) {
        p->published_state = raw;
        p->published_since_ms = now_ms;
        p->candidate_state = 0;
        return raw;
    }
    int cur_sev = state_severity(p->published_state);
    if (cur_sev < 0) {
        p->published_state = raw;
        p->published_since_ms = now_ms;
        p->candidate_state = 0;
        return raw;
    }
    if (raw == p->published_state) {
        p->candidate_state = 0;
        return raw;
    }
    if (state_severity(raw) > cur_sev) {
        /* Worsening: hold a brief wobble before showing DELAYED; FROZEN is
         * already well past the exposure-aware wait limit. */
        if (raw == FINDER_PVSTATE_DELAYED) {
            if (p->candidate_state != raw) {
                p->candidate_state = raw;
                p->candidate_since_ms = now_ms;
            }
            if ((now_ms - p->candidate_since_ms) < FINDER_DIAG_PV_DELAYED_HOLD_MS) {
                return p->published_state;
            }
        }
        p->published_state = raw;
        p->published_since_ms = now_ms;
        p->candidate_state = 0;
        return raw;
    }
    /* Recovery (new frame arrived): show immediately. */
    p->published_state = raw;
    p->published_since_ms = now_ms;
    p->candidate_state = 0;
    return raw;
}

void finder_pv_compute(finder_preview_health_t *p, int64_t now_ms,
                       bool link_paired, bool paused,
                       finder_preview_metrics_t *out)
{
    if (out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    out->update_age_ms = -1;
    out->new_frame_age_ms = -1;
    out->update_fps = -1.0f;
    out->source_fps = -1.0f;
    out->state = FINDER_PVSTATE_UNKNOWN;
    if (p == NULL) {
        return;
    }
    out->session_active = p->session_active;
    out->have_update = p->have_update;
    out->have_jpeg = p->have_jpeg;
    out->last_update_ms = p->last_update_ms;
    out->last_jpeg_ms = p->last_jpeg_ms;
    out->exposure_known = p->exposure_known;
    out->exposure_ms = p->exposure_ms;
    out->have_host_state = p->host_state_known;
    copy_text(out->host_state, sizeof(out->host_state), p->host_state);
    out->decode_errors = p->decode_errors;
    out->transport_errors = p->transport_errors;
    out->jpeg_frames = p->jpeg_frames;
    out->rendered_frames = p->rendered_frames;
    out->meta_only_frames = p->meta_only_frames;
    out->source_changes = p->source_changes;
    out->last_render_ms = p->last_render_ms;
    if (p->have_update && p->last_update_ms > 0) {
        out->update_age_ms = age_since(now_ms, p->last_update_ms);
    }
    if (p->have_source_identity && p->last_new_source_ms > 0) {
        out->have_new_source = true;
        out->new_frame_age_ms = age_since(now_ms, p->last_new_source_ms);
    }
    if (p->have_update && p->session_active) {
        out->update_fps = window_rate(p->update_stamps, p->update_count,
                                      now_ms, p->first_sample_ms);
    }
    if (p->have_source_identity && p->session_active) {
        out->source_fps_known = true;
        out->source_fps = window_rate(p->source_stamps, p->source_count,
                                      now_ms, p->first_sample_ms);
    }

    if (!link_paired) {
        /* USB/link down: cannot observe preview; never claim frozen. */
        p->published_state = FINDER_PVSTATE_UNKNOWN;
        p->candidate_state = 0;
        out->state = FINDER_PVSTATE_UNKNOWN;
        out->confirmed = false;
        return;
    }
    if (paused) {
        p->published_state = FINDER_PVSTATE_UNKNOWN;
        p->candidate_state = 0;
        out->state = FINDER_PVSTATE_UNKNOWN;
        out->confirmed = false;
        return;
    }
    if (p->session_active && !p->have_session_frame) {
        uint8_t raw = p->restoring ? FINDER_PVSTATE_RESTORING : FINDER_PVSTATE_STARTING;
        out->state = stabilize_state(p, raw, now_ms);
        out->confirmed = true;
        return;
    }
    if (!p->session_active) {
        if (p->restoring) {
            out->state = stabilize_state(p, FINDER_PVSTATE_RESTORING, now_ms);
            out->confirmed = true;
            return;
        }
        out->state = stabilize_state(p, FINDER_PVSTATE_UNKNOWN, now_ms);
        out->confirmed = false;
        return;
    }

    bool exp_valid = p->exposure_known && p->exposure_ms > 0.0f;
    int64_t live_limit = 2500;
    int64_t wait_limit = 30000;
    if (exp_valid) {
        double live = (double)p->exposure_ms * 1.5;
        if (live > (double)live_limit) {
            live_limit = (int64_t)live;
        }
        double wait = (double)p->exposure_ms * 3.0;
        if (wait < 15000.0) {
            wait = 15000.0;
        }
        if (wait > 120000.0) {
            wait = 120000.0;
        }
        wait_limit = (int64_t)wait;
    }
    int64_t age = out->have_new_source ? out->new_frame_age_ms : -1;
    bool host_live = p->host_state_known && text_eq(p->host_state, "live");
    bool host_waiting = p->host_state_known && text_eq(p->host_state, "waiting");
    bool host_stalled = p->host_state_known && text_eq(p->host_state, "stalled");

    uint8_t raw = FINDER_PVSTATE_UNKNOWN;
    bool confirmed = false;
    if (host_stalled) {
        raw = FINDER_PVSTATE_FROZEN;
        confirmed = true;
    }
    if (raw == FINDER_PVSTATE_UNKNOWN && age >= 0) {
        if (age <= live_limit) {
            if (exp_valid && p->exposure_ms >= 1000.0f &&
                (float)age <= p->exposure_ms * 1.5f) {
                raw = FINDER_PVSTATE_WAITING;
            } else {
                raw = FINDER_PVSTATE_LIVE;
            }
        } else if (age <= wait_limit) {
            if (exp_valid && (float)age <= p->exposure_ms * 1.5f) {
                raw = FINDER_PVSTATE_WAITING;
            } else {
                raw = FINDER_PVSTATE_DELAYED;
            }
        } else {
            raw = FINDER_PVSTATE_FROZEN;
        }
        if (host_waiting && raw == FINDER_PVSTATE_LIVE) {
            raw = FINDER_PVSTATE_WAITING;
        }
        confirmed = true;
    }
    if (raw == FINDER_PVSTATE_UNKNOWN && p->host_state_known) {
        if (host_live) {
            raw = FINDER_PVSTATE_LIVE;
            confirmed = true;
        } else if (host_waiting) {
            raw = FINDER_PVSTATE_WAITING;
            confirmed = true;
        }
    }
    if (raw == FINDER_PVSTATE_UNKNOWN) {
        /* Repeated identical frames or missing identity: show local update
         * age only; never invent a camera frame rate or frozen state. */
        out->state = stabilize_state(p, FINDER_PVSTATE_UNKNOWN, now_ms);
        out->confirmed = false;
        return;
    }
    out->state = stabilize_state(p, raw, now_ms);
    out->confirmed = confirmed;
}

/* ---- layered report ------------------------------------------------------ */

static finder_diag_layer_status_t *layer(finder_diag_report_t *out, uint8_t which)
{
    return &out->layers[which];
}

static void set_layer(finder_diag_layer_status_t *l, uint8_t state, int64_t updated_ms,
                      bool confirmed, const char *reason, const char *detail)
{
    memset(l, 0, sizeof(*l));
    l->state = state;
    l->updated_ms = updated_ms;
    l->confirmed = confirmed;
    l->reason[0] = '\0';
    l->detail[0] = '\0';
    copy_text(l->reason, sizeof(l->reason), reason);
    copy_text(l->detail, sizeof(l->detail), detail);
}

void finder_diag_compute(const finder_diag_facts_t *facts,
                         const finder_diag_host_t *host,
                         finder_preview_health_t *pv,
                         bool preview_paused,
                         finder_diag_report_t *out)
{
    if (facts == NULL || out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    out->host_age_ms = -1;
    int64_t now = facts->now_ms;
    bool usb_ever = facts->last_usb_rx_ms > 0;
    bool usb_recent = usb_ever && now >= facts->last_usb_rx_ms &&
                      (now - facts->last_usb_rx_ms) <= FINDER_DIAG_USB_SILENCE_MS;
    bool host_fresh = finder_diag_host_fresh(host, now) && usb_recent;
    out->host_fresh = host_fresh;
    if (host != NULL && host->valid && host->received_ms > 0) {
        out->host_age_ms = age_since(now, host->received_ms);
    }
    if (host_fresh && host != NULL) {
        copy_text(out->last_error_category, sizeof(out->last_error_category),
                  host->last_error_category);
    }
    bool auth_error_recent = facts->last_auth_error_ms > 0 &&
                             now >= facts->last_auth_error_ms &&
                             (now - facts->last_auth_error_ms) <= FINDER_DIAG_AUTH_ERROR_HOLD_MS &&
                             facts->last_auth_error_ms > facts->last_auth_ok_ms;
    bool auth_ok_recent = facts->last_auth_ok_ms > 0 &&
                          now >= facts->last_auth_ok_ms &&
                          (now - facts->last_auth_ok_ms) <= FINDER_DIAG_HOST_STALE_MS;
    const char *usb_reason = usb_recent ? "host_status_unavailable" : "usb_unavailable";

    finder_pv_compute(pv, now,
                      facts->link_state == FINDER_DIAG_LINK_PAIRED && usb_recent,
                      preview_paused || !usb_recent, &out->preview);

    /* Firmware: the display task is running by definition. */
    set_layer(layer(out, FINDER_DIAG_LAYER_FIRMWARE), FINDER_DIAG_ST_READY,
              now, true, "running", "");

    /* USB transport. */
    if (!usb_ever) {
        set_layer(layer(out, FINDER_DIAG_LAYER_USB), FINDER_DIAG_ST_STARTING,
                  now, false, "waiting_for_host", "");
    } else if (!usb_recent) {
        set_layer(layer(out, FINDER_DIAG_LAYER_USB), FINDER_DIAG_ST_RECOVERING,
                  facts->last_usb_rx_ms, false, "usb_silent", "");
        layer(out, FINDER_DIAG_LAYER_USB)->recovering = true;
    } else {
        set_layer(layer(out, FINDER_DIAG_LAYER_USB), FINDER_DIAG_ST_READY,
                  facts->last_usb_rx_ms, true, "usb_active", "");
    }

    /* Authentication. */
    finder_diag_layer_status_t *auth = layer(out, FINDER_DIAG_LAYER_AUTH);
    if (facts->link_state == FINDER_DIAG_LINK_REVOKED) {
        set_layer(auth, FINDER_DIAG_ST_ERROR, now, true, "revoked", "");
    } else if (facts->link_state == FINDER_DIAG_LINK_UNPAIRED) {
        set_layer(auth, FINDER_DIAG_ST_UNAVAILABLE, now, true, "pairing_required", "");
    } else if (facts->link_state == FINDER_DIAG_LINK_STARTING) {
        set_layer(auth, FINDER_DIAG_ST_STARTING, now, false,
                  usb_recent ? "usb_connected" : "waiting_for_host", "");
    } else if (!usb_recent) {
        set_layer(auth, FINDER_DIAG_ST_UNKNOWN, facts->last_usb_rx_ms, false,
                  "usb_unavailable", "");
    } else if (auth_error_recent && !host_fresh) {
        set_layer(auth, FINDER_DIAG_ST_ERROR, facts->last_auth_error_ms, true,
                  "auth_failed", "");
    } else if (host_fresh || auth_ok_recent) {
        set_layer(auth, FINDER_DIAG_ST_READY,
                  host_fresh ? host->received_ms : facts->last_auth_ok_ms,
                  true, "verified", "");
    } else {
        set_layer(auth, FINDER_DIAG_ST_STARTING, now, false, "authenticating", "");
    }

    /* Relay, Gateway, SharpCap, Adapter come from the relay diagnostics reply. */
    finder_diag_layer_status_t *relay = layer(out, FINDER_DIAG_LAYER_RELAY);
    finder_diag_layer_status_t *gw = layer(out, FINDER_DIAG_LAYER_GATEWAY);
    finder_diag_layer_status_t *sc = layer(out, FINDER_DIAG_LAYER_SHARPCAP);
    finder_diag_layer_status_t *ad = layer(out, FINDER_DIAG_LAYER_ADAPTER);
    if (host_fresh) {
        int64_t ts = host->received_ms;
        if (text_eq(host->relay_status, "ready") || text_eq(host->relay_status, "paired")) {
            set_layer(relay, FINDER_DIAG_ST_READY, ts, true, "", "");
        } else if (text_eq(host->relay_status, "starting")) {
            set_layer(relay, FINDER_DIAG_ST_STARTING, ts, true, "relay_starting", "");
        } else if (text_eq(host->relay_status, "waiting")) {
            set_layer(relay, FINDER_DIAG_ST_RECOVERING, ts, true, "relay_waiting", "");
            relay->recovering = true;
        } else if (text_eq(host->relay_status, "unavailable")) {
            set_layer(relay, FINDER_DIAG_ST_UNAVAILABLE, ts, true, "relay_unavailable", "");
        } else {
            set_layer(relay, FINDER_DIAG_ST_UNKNOWN, ts, false, "relay_status_unknown", "");
        }

        if (text_eq(host->gateway_status, "ready")) {
            set_layer(gw, FINDER_DIAG_ST_READY, ts, true, "", host->gateway_build);
        } else if (text_eq(host->gateway_status, "starting")) {
            set_layer(gw, FINDER_DIAG_ST_STARTING, ts, true, "gateway_starting", "");
        } else if (text_eq(host->gateway_status, "unavailable")) {
            set_layer(gw, FINDER_DIAG_ST_UNAVAILABLE, ts, true, "gateway_offline", "");
        } else {
            set_layer(gw, FINDER_DIAG_ST_UNKNOWN, ts, false, "gateway_status_unknown", "");
        }

        if (text_eq(host->sharpcap_status, "running")) {
            set_layer(sc, FINDER_DIAG_ST_READY, ts, true, "", "");
        } else if (text_eq(host->sharpcap_status, "offline")) {
            set_layer(sc, FINDER_DIAG_ST_UNAVAILABLE, ts, true, "sharpcap_offline", "");
        } else {
            set_layer(sc, FINDER_DIAG_ST_UNKNOWN, ts, false, "sharpcap_status_unknown", "");
        }

        if (text_eq(host->adapter_status, "ready")) {
            set_layer(ad, FINDER_DIAG_ST_READY, ts, true, "", host->adapter_build);
        } else if (text_eq(host->adapter_status, "unavailable")) {
            set_layer(ad, FINDER_DIAG_ST_UNAVAILABLE, ts, true, "adapter_unavailable", "");
        } else {
            set_layer(ad, FINDER_DIAG_ST_UNKNOWN, ts, false, "adapter_status_unknown", "");
        }
    } else {
        int64_t ts = (host != NULL && host->valid) ? host->received_ms : 0;
        set_layer(relay, FINDER_DIAG_ST_UNKNOWN, ts, false, usb_reason, "");
        set_layer(gw, FINDER_DIAG_ST_UNKNOWN, ts, false, usb_reason, "");
        set_layer(sc, FINDER_DIAG_ST_UNKNOWN, ts, false, usb_reason, "");
        set_layer(ad, FINDER_DIAG_ST_UNKNOWN, ts, false, usb_reason, "");
    }

    /* Camera: device camera.get poll first, relay-observed fallback. */
    finder_diag_layer_status_t *cam = layer(out, FINDER_DIAG_LAYER_CAMERA);
    bool cam_fresh = facts->camera_poll_ok && facts->camera_updated_ms > 0 &&
                     now >= facts->camera_updated_ms &&
                     (now - facts->camera_updated_ms) <= FINDER_DIAG_CAMERA_STALE_MS;
    if (cam_fresh) {
        if (facts->camera_connected) {
            set_layer(cam, FINDER_DIAG_ST_READY, facts->camera_updated_ms, true,
                      "", facts->camera_name);
        } else {
            const char *reason = (facts->camera_device_state == FINDER_DIAG_CAM_STATE_MISSING ||
                                  facts->camera_device_state == FINDER_DIAG_CAM_STATE_NONE)
                                     ? "no_camera" : "disconnected";
            set_layer(cam, FINDER_DIAG_ST_UNAVAILABLE, facts->camera_updated_ms, true,
                      reason, facts->camera_name);
        }
    } else if (host_fresh) {
        int64_t ts = host->received_ms;
        if (text_eq(host->camera_status, "ready")) {
            set_layer(cam, FINDER_DIAG_ST_READY, ts, true, "",
                      facts->camera_name[0] != '\0' ? facts->camera_name : host->camera_name);
        } else if (text_eq(host->camera_status, "no_camera")) {
            set_layer(cam, FINDER_DIAG_ST_UNAVAILABLE, ts, true, "no_camera", "");
        } else if (text_eq(host->camera_status, "disconnected")) {
            set_layer(cam, FINDER_DIAG_ST_UNAVAILABLE, ts, true, "disconnected", "");
        } else {
            set_layer(cam, FINDER_DIAG_ST_UNKNOWN, ts, false, "camera_status_unknown", "");
        }
    } else {
        set_layer(cam, FINDER_DIAG_ST_UNKNOWN, facts->camera_updated_ms, false,
                  usb_reason, facts->camera_name);
    }

    /* Preview layer from the preview health metrics. */
    finder_diag_layer_status_t *pvl = layer(out, FINDER_DIAG_LAYER_PREVIEW);
    const finder_preview_metrics_t *pm = &out->preview;
    switch (pm->state) {
    case FINDER_PVSTATE_LIVE:
        set_layer(pvl, FINDER_DIAG_ST_READY, pm->last_update_ms, true, "preview_live", "");
        break;
    case FINDER_PVSTATE_WAITING:
        set_layer(pvl, FINDER_DIAG_ST_STARTING, pm->last_update_ms, true, "exposure_wait", "");
        break;
    case FINDER_PVSTATE_DELAYED:
        set_layer(pvl, FINDER_DIAG_ST_RECOVERING, pm->last_update_ms, true, "preview_delayed", "");
        break;
    case FINDER_PVSTATE_FROZEN:
        set_layer(pvl, FINDER_DIAG_ST_ERROR, pm->last_update_ms, true, "preview_frozen", "");
        break;
    case FINDER_PVSTATE_STARTING:
        set_layer(pvl, FINDER_DIAG_ST_STARTING, now, true, "starting_preview", "");
        break;
    case FINDER_PVSTATE_RESTORING:
        set_layer(pvl, FINDER_DIAG_ST_RECOVERING, now, true, "restoring_preview", "");
        pvl->recovering = true;
        break;
    default:
        set_layer(pvl, FINDER_DIAG_ST_UNKNOWN, pm->last_update_ms, false,
                  preview_paused ? "preview_paused" : "preview_unknown", "");
        break;
    }

    /* Primary prompt (only what current evidence proves). */
    uint8_t primary;
    bool recovering = false;
    if (facts->link_state == FINDER_DIAG_LINK_REVOKED) {
        primary = FINDER_PRIMARY_PAIRING_REQUIRED;
    } else if (facts->link_state == FINDER_DIAG_LINK_PAIRED &&
               auth_error_recent && !host_fresh) {
        primary = FINDER_PRIMARY_AUTH_FAILED;
    } else if (!usb_ever) {
        primary = FINDER_PRIMARY_WAITING_FOR_HOST;
    } else if (!usb_recent) {
        primary = FINDER_PRIMARY_RECONNECTING;
        recovering = true;
    } else if (facts->link_state == FINDER_DIAG_LINK_UNPAIRED) {
        primary = FINDER_PRIMARY_PAIRING_REQUIRED;
    } else if (facts->link_state == FINDER_DIAG_LINK_STARTING) {
        primary = FINDER_PRIMARY_USB_CONNECTED;
    } else {
        /* Paired with recent USB traffic. */
        if (!host_fresh && !auth_ok_recent && !auth_error_recent) {
            primary = FINDER_PRIMARY_AUTHENTICATING;
            recovering = true;
        } else if (host_fresh) {
            if (gw->state == FINDER_DIAG_ST_STARTING) {
                primary = FINDER_PRIMARY_GATEWAY_STARTING;
            } else if (gw->state == FINDER_DIAG_ST_UNAVAILABLE) {
                primary = FINDER_PRIMARY_GATEWAY_OFFLINE;
            } else if (gw->state != FINDER_DIAG_ST_READY) {
                primary = FINDER_PRIMARY_HOST_CONNECTED;
            } else if (sc->state == FINDER_DIAG_ST_UNAVAILABLE) {
                primary = FINDER_PRIMARY_SHARPCAP_OFFLINE;
            } else if (ad->state == FINDER_DIAG_ST_UNAVAILABLE &&
                       sc->state != FINDER_DIAG_ST_READY) {
                primary = FINDER_PRIMARY_SHARPCAP_UNAVAILABLE;
            } else if (ad->state == FINDER_DIAG_ST_UNAVAILABLE) {
                primary = FINDER_PRIMARY_ADAPTER_UNAVAILABLE;
            } else if (ad->state != FINDER_DIAG_ST_READY) {
                primary = FINDER_PRIMARY_HOST_CONNECTED;
            } else if (cam->state == FINDER_DIAG_ST_UNAVAILABLE) {
                primary = FINDER_PRIMARY_NO_CAMERA;
            } else if (cam->state != FINDER_DIAG_ST_READY) {
                primary = FINDER_PRIMARY_WAITING_CAMERA;
            } else {
                switch (pm->state) {
                case FINDER_PVSTATE_STARTING:
                    primary = FINDER_PRIMARY_STARTING_PREVIEW;
                    break;
                case FINDER_PVSTATE_RESTORING:
                    primary = FINDER_PRIMARY_RESTORING_PREVIEW;
                    recovering = true;
                    break;
                case FINDER_PVSTATE_DELAYED:
                    primary = FINDER_PRIMARY_PREVIEW_DELAYED;
                    break;
                case FINDER_PVSTATE_FROZEN:
                    primary = FINDER_PRIMARY_PREVIEW_FROZEN;
                    break;
                case FINDER_PVSTATE_LIVE:
                    primary = FINDER_PRIMARY_READY;
                    break;
                case FINDER_PVSTATE_WAITING:
                default:
                    primary = FINDER_PRIMARY_CAMERA_READY;
                    break;
                }
            }
        } else if (auth_ok_recent) {
            primary = FINDER_PRIMARY_HOST_CONNECTED;
        } else {
            primary = FINDER_PRIMARY_AUTHENTICATING;
            recovering = true;
        }
    }
    out->primary = primary;
    out->primary_recovering = recovering;
}

const char *finder_diag_primary_text(uint8_t primary)
{
    switch (primary) {
    case FINDER_PRIMARY_WAITING_FOR_HOST: return "Waiting for host";
    case FINDER_PRIMARY_USB_CONNECTED: return "USB connected";
    case FINDER_PRIMARY_PAIRING_REQUIRED: return "Pairing required";
    case FINDER_PRIMARY_AUTHENTICATING: return "Authenticating";
    case FINDER_PRIMARY_AUTH_FAILED: return "Authentication failed";
    case FINDER_PRIMARY_HOST_CONNECTED: return "Host connected";
    case FINDER_PRIMARY_GATEWAY_STARTING: return "Gateway starting";
    case FINDER_PRIMARY_GATEWAY_OFFLINE: return "Gateway offline";
    case FINDER_PRIMARY_SHARPCAP_OFFLINE: return "SharpCap offline";
    case FINDER_PRIMARY_SHARPCAP_UNAVAILABLE: return "SharpCap unavailable";
    case FINDER_PRIMARY_ADAPTER_UNAVAILABLE: return "Adapter unavailable";
    case FINDER_PRIMARY_NO_CAMERA: return "No camera";
    case FINDER_PRIMARY_WAITING_CAMERA: return "Waiting for camera...";
    case FINDER_PRIMARY_CAMERA_READY: return "Camera ready";
    case FINDER_PRIMARY_STARTING_PREVIEW: return "Starting preview";
    case FINDER_PRIMARY_RESTORING_PREVIEW: return "Restoring preview";
    case FINDER_PRIMARY_PREVIEW_DELAYED: return "Preview delayed";
    case FINDER_PRIMARY_PREVIEW_FROZEN: return "Preview frozen";
    case FINDER_PRIMARY_READY: return "Ready";
    case FINDER_PRIMARY_RECONNECTING: return "Reconnecting...";
    default: return "Unknown";
    }
}

uint8_t finder_diag_primary_role(uint8_t primary)
{
    switch (primary) {
    case FINDER_PRIMARY_READY:
        return FINDER_DIAG_ROLE_OK;
    case FINDER_PRIMARY_PAIRING_REQUIRED:
        return FINDER_DIAG_ROLE_ACCENT;
    case FINDER_PRIMARY_AUTH_FAILED:
    case FINDER_PRIMARY_GATEWAY_OFFLINE:
    case FINDER_PRIMARY_SHARPCAP_OFFLINE:
    case FINDER_PRIMARY_SHARPCAP_UNAVAILABLE:
    case FINDER_PRIMARY_ADAPTER_UNAVAILABLE:
    case FINDER_PRIMARY_PREVIEW_FROZEN:
        return FINDER_DIAG_ROLE_BAD;
    case FINDER_PRIMARY_NO_CAMERA:
    case FINDER_PRIMARY_CAMERA_READY:
    case FINDER_PRIMARY_PREVIEW_DELAYED:
    case FINDER_PRIMARY_RECONNECTING:
    case FINDER_PRIMARY_WAITING_FOR_HOST:
    case FINDER_PRIMARY_USB_CONNECTED:
    case FINDER_PRIMARY_AUTHENTICATING:
    case FINDER_PRIMARY_HOST_CONNECTED:
    case FINDER_PRIMARY_GATEWAY_STARTING:
    case FINDER_PRIMARY_WAITING_CAMERA:
    case FINDER_PRIMARY_STARTING_PREVIEW:
    case FINDER_PRIMARY_RESTORING_PREVIEW:
    default:
        return FINDER_DIAG_ROLE_INFO;
    }
}

const char *finder_diag_preview_state_text(uint8_t pv_state)
{
    switch (pv_state) {
    case FINDER_PVSTATE_STARTING: return "Starting";
    case FINDER_PVSTATE_RESTORING: return "Restoring";
    case FINDER_PVSTATE_LIVE: return "Active";
    case FINDER_PVSTATE_WAITING: return "Waiting exposure";
    case FINDER_PVSTATE_DELAYED: return "Delayed";
    case FINDER_PVSTATE_FROZEN: return "Frozen";
    default: return "Unknown";
    }
}

const char *finder_diag_state_text(uint8_t state)
{
    switch (state) {
    case FINDER_DIAG_ST_STARTING: return "Starting";
    case FINDER_DIAG_ST_READY: return "Ready";
    case FINDER_DIAG_ST_UNAVAILABLE: return "Unavailable";
    case FINDER_DIAG_ST_ERROR: return "Error";
    case FINDER_DIAG_ST_RECOVERING: return "Recovering";
    default: return "Unknown";
    }
}

const char *finder_diag_layer_value(const finder_diag_report_t *report,
                                    uint8_t layer_id)
{
    if (report == NULL || layer_id >= FINDER_DIAG_LAYER_COUNT) {
        return "Unknown";
    }
    const finder_diag_layer_status_t *l = &report->layers[layer_id];
    switch (layer_id) {
    case FINDER_DIAG_LAYER_FIRMWARE:
        return "Ready";
    case FINDER_DIAG_LAYER_USB:
        switch (l->state) {
        case FINDER_DIAG_ST_READY: return "Connected";
        case FINDER_DIAG_ST_RECOVERING: return "Reconnecting";
        case FINDER_DIAG_ST_STARTING: return "Waiting for host";
        default: return "Unknown";
        }
    case FINDER_DIAG_LAYER_RELAY:
        switch (l->state) {
        case FINDER_DIAG_ST_READY: return "Ready";
        case FINDER_DIAG_ST_STARTING: return "Starting";
        case FINDER_DIAG_ST_RECOVERING: return "Recovering";
        case FINDER_DIAG_ST_UNAVAILABLE: return "Unavailable";
        default: return "Unknown";
        }
    case FINDER_DIAG_LAYER_AUTH:
        switch (l->state) {
        case FINDER_DIAG_ST_READY: return "Verified";
        case FINDER_DIAG_ST_STARTING: return "Authenticating";
        case FINDER_DIAG_ST_UNAVAILABLE:
            return text_eq(l->reason, "pairing_required") ? "Pairing required" : "Unavailable";
        case FINDER_DIAG_ST_ERROR:
            return text_eq(l->reason, "revoked") ? "Revoked" : "Authentication failed";
        default: return "Unknown";
        }
    case FINDER_DIAG_LAYER_GATEWAY:
        switch (l->state) {
        case FINDER_DIAG_ST_READY: return "Ready";
        case FINDER_DIAG_ST_STARTING: return "Starting";
        case FINDER_DIAG_ST_UNAVAILABLE: return "Offline";
        default: return "Unknown";
        }
    case FINDER_DIAG_LAYER_SHARPCAP:
        switch (l->state) {
        case FINDER_DIAG_ST_READY: return "Running";
        case FINDER_DIAG_ST_UNAVAILABLE:
            return text_eq(l->reason, "sharpcap_offline") ? "Offline" : "Unavailable";
        default: return "Unknown";
        }
    case FINDER_DIAG_LAYER_ADAPTER:
        switch (l->state) {
        case FINDER_DIAG_ST_READY: return "Ready";
        case FINDER_DIAG_ST_UNAVAILABLE: return "Unavailable";
        default: return "Unknown";
        }
    case FINDER_DIAG_LAYER_CAMERA:
        switch (l->state) {
        case FINDER_DIAG_ST_READY:
            return l->detail[0] != '\0' ? l->detail : "Ready";
        case FINDER_DIAG_ST_UNAVAILABLE:
            return text_eq(l->reason, "disconnected") ? "Disconnected" : "No camera";
        default:
            return "Unknown";
        }
    case FINDER_DIAG_LAYER_PREVIEW:
        if (l->state == FINDER_DIAG_ST_READY) return "Active";
        if (text_eq(l->reason, "exposure_wait")) return "Waiting exposure";
        if (text_eq(l->reason, "preview_delayed")) return "Delayed";
        if (text_eq(l->reason, "preview_frozen")) return "Frozen";
        if (text_eq(l->reason, "starting_preview")) return "Starting";
        if (text_eq(l->reason, "restoring_preview")) return "Restoring";
        if (text_eq(l->reason, "preview_paused")) return "Paused";
        return "Unknown";
    default:
        return finder_diag_state_text(l->state);
    }
}
