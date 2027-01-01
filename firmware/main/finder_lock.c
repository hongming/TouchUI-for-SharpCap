#include "finder_lock.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

#include "finder_reticle.h"

static float ring_radius_arcmin(const finder_reticle_ring_spec_t *spec)
{
    /* Ring specs carry diameters in true sky degrees; radius in arcminutes
     * is (diameter / 2) * 60 = diameter * 30. */
    return spec->diameter_deg * 30.0f;
}

int finder_lock_ring_strict(uint8_t reticle_mode, float offset_arcmin)
{
    if (!isfinite(offset_arcmin) || offset_arcmin < 0.0f) {
        return -2;
    }
    int n = 0;
    const finder_reticle_ring_spec_t *specs =
        finder_reticle_ring_specs(reticle_mode, &n);
    if (specs == NULL || n <= 0) {
        return -2;
    }
    for (int i = 0; i < n; i++) {
        float radius = ring_radius_arcmin(&specs[i]);
        if (radius > 0.0f && offset_arcmin <= radius) {
            return i;
        }
    }
    return -1;
}

finder_lock_ring_state_t finder_lock_ring_classify(uint8_t reticle_mode,
                                                   float offset_arcmin,
                                                   int *out_index)
{
    if (out_index != NULL) {
        *out_index = -1;
    }
    if (!isfinite(offset_arcmin) || offset_arcmin < 0.0f) {
        return FINDER_LOCK_RING_NONE;
    }
    int n = 0;
    const finder_reticle_ring_spec_t *specs =
        finder_reticle_ring_specs(reticle_mode, &n);
    if (specs == NULL || n <= 0) {
        return FINDER_LOCK_RING_NONE;
    }
    /* Near-boundary check first (nearest ring boundary wins). */
    int near_idx = -1;
    float best_diff = 0.0f;
    for (int i = 0; i < n; i++) {
        float radius = ring_radius_arcmin(&specs[i]);
        if (radius <= 0.0f) {
            continue;
        }
        float diff = fabsf(offset_arcmin - radius);
        if (diff <= FINDER_LOCK_RING_TOLERANCE_ARCMIN &&
            (near_idx < 0 || diff < best_diff)) {
            near_idx = i;
            best_diff = diff;
        }
    }
    if (near_idx >= 0) {
        if (out_index != NULL) *out_index = near_idx;
        return FINDER_LOCK_RING_NEAR;
    }
    for (int i = 0; i < n; i++) {
        float radius = ring_radius_arcmin(&specs[i]);
        if (radius > 0.0f && offset_arcmin <= radius) {
            if (out_index != NULL) *out_index = i;
            return FINDER_LOCK_RING_WITHIN;
        }
    }
    return FINDER_LOCK_RING_OUTSIDE;
}

finder_lock_status_t finder_lock_effective(bool paired,
                                           const char *validity_state,
                                           bool solution_match,
                                           bool profile_match,
                                           bool host_position_valid,
                                           bool host_have_offset,
                                           const char *host_status,
                                           float offset_arcmin)
{
    if (!paired || host_status == NULL || host_status[0] == '\0') {
        return FINDER_LOCK_STATUS_POSITION_UNCERTAIN;
    }
    if (validity_state == NULL || strcmp(validity_state, "FRESH") != 0) {
        if (validity_state != NULL && strcmp(validity_state, "UNKNOWN") == 0) {
            return FINDER_LOCK_STATUS_POSITION_UNCERTAIN;
        }
        return FINDER_LOCK_STATUS_SOLVE_REQUIRED;
    }
    if (!solution_match || !profile_match) {
        return FINDER_LOCK_STATUS_POSITION_UNCERTAIN;
    }
    if (strcmp(host_status, "UNCALIBRATED") == 0) {
        return FINDER_LOCK_STATUS_UNCALIBRATED;
    }
    if (!host_position_valid) {
        if (strcmp(host_status, "SOLVE_REQUIRED") == 0) {
            return FINDER_LOCK_STATUS_SOLVE_REQUIRED;
        }
        return FINDER_LOCK_STATUS_POSITION_UNCERTAIN;
    }
    if (host_have_offset && isfinite(offset_arcmin) && offset_arcmin >= 0.0f) {
        return offset_arcmin < FINDER_LOCK_NEAR_CENTER_ARCMIN
                   ? FINDER_LOCK_STATUS_NEAR_CENTER
                   : FINDER_LOCK_STATUS_OFFSET;
    }
    if (strcmp(host_status, "SOLVE_REQUIRED") == 0) {
        return FINDER_LOCK_STATUS_SOLVE_REQUIRED;
    }
    return FINDER_LOCK_STATUS_POSITION_UNCERTAIN;
}

const char *finder_lock_status_text(finder_lock_status_t status)
{
    switch (status) {
    case FINDER_LOCK_STATUS_NEAR_CENTER:   return "Near center";
    case FINDER_LOCK_STATUS_OFFSET:        return "Offset";
    case FINDER_LOCK_STATUS_UNCALIBRATED:  return "Uncalibrated";
    case FINDER_LOCK_STATUS_SOLVE_REQUIRED: return "Solve required";
    case FINDER_LOCK_STATUS_POSITION_UNCERTAIN:
    default:                               return "Position uncertain";
    }
}

void finder_lock_format_offset(float offset_arcmin, char *buf, size_t n)
{
    if (buf == NULL || n == 0) {
        return;
    }
    buf[0] = '\0';
    if (!isfinite(offset_arcmin) || offset_arcmin < 0.0f) {
        return;
    }
    if (offset_arcmin < 1.0f) {
        snprintf(buf, n, "Offset <1\xE2\x80\xB2");
    } else if (offset_arcmin < 59.95f) {
        snprintf(buf, n, "Offset %.1f\xE2\x80\xB2", (double)offset_arcmin);
    } else {
        snprintf(buf, n, "Offset %.2f\xC2\xB0", (double)(offset_arcmin / 60.0f));
    }
}

void finder_lock_format_ring(uint8_t reticle_mode, float offset_arcmin,
                             char *buf, size_t n)
{
    if (buf == NULL || n == 0) {
        return;
    }
    buf[0] = '\0';
    int idx = -1;
    finder_lock_ring_state_t state =
        finder_lock_ring_classify(reticle_mode, offset_arcmin, &idx);
    if (state == FINDER_LOCK_RING_NONE) {
        return;
    }
    int count = 0;
    const finder_reticle_ring_spec_t *specs =
        finder_reticle_ring_specs(reticle_mode, &count);
    if (specs == NULL || count <= 0) {
        return;
    }
    if (state == FINDER_LOCK_RING_OUTSIDE) {
        snprintf(buf, n, "Outside %s ring", specs[count - 1].label);
    } else if (idx >= 0 && idx < count) {
        snprintf(buf, n, "%s %s ring",
                 state == FINDER_LOCK_RING_NEAR ? "Near" : "Within",
                 specs[idx].label);
    }
}

void finder_lock_secondary_name(const char *id, const char *full_name,
                                char *buf, size_t n)
{
    if (buf == NULL || n == 0) {
        return;
    }
    buf[0] = '\0';
    if (full_name == NULL) {
        return;
    }
    size_t id_len = (id == NULL) ? 0 : strlen(id);
    const char *src = full_name;
    if (id_len > 0 && strncmp(full_name, id, id_len) == 0 &&
        full_name[id_len] == ' ' && full_name[id_len + 1] == '/' &&
        full_name[id_len + 2] == ' ') {
        src = full_name + id_len + 3;
    } else if (id != NULL && strcmp(full_name, id) == 0) {
        return;
    }
    while (*src == ' ') src++;
    if (*src == '\0') {
        return;
    }
    snprintf(buf, n, "%s", src);
}

void finder_lock_format_summary(const char *id, finder_lock_status_t status,
                                float offset_arcmin, uint8_t reticle_mode,
                                bool in_frame, char *buf, size_t n)
{
    if (buf == NULL || n == 0) {
        return;
    }
    const char *name = (id != NULL && id[0] != '\0') ? id : "Target";
    if (status == FINDER_LOCK_STATUS_OFFSET ||
        status == FINDER_LOCK_STATUS_NEAR_CENTER) {
        char offset[40];
        finder_lock_format_offset(offset_arcmin, offset, sizeof(offset));
        int used = snprintf(buf, n, "%s  %s", name, offset);
        if (status == FINDER_LOCK_STATUS_NEAR_CENTER &&
            used > 0 && (size_t)used < n) {
            used += snprintf(buf + used, n - (size_t)used, "  Near center");
        }
        char ring[48];
        finder_lock_format_ring(reticle_mode, offset_arcmin, ring, sizeof(ring));
        if (ring[0] != '\0' && used > 0 && (size_t)used < n) {
            used += snprintf(buf + used, n - (size_t)used, "  %s", ring);
        }
        if (!in_frame && used > 0 && (size_t)used < n) {
            snprintf(buf + used, n - (size_t)used, "  Outside finder");
        }
        return;
    }
    const char *extra = "";
    if (status == FINDER_LOCK_STATUS_UNCALIBRATED && !in_frame) {
        extra = "  Outside finder";
    }
    snprintf(buf, n, "%s  %s%s", name, finder_lock_status_text(status), extra);
}

bool finder_lock_label_box(int target_x, int target_y,
                           int label_w, int label_h,
                           int img_x0, int img_y0, int img_x1, int img_y1,
                           int view_w, int view_h,
                           int *out_x, int *out_y)
{
    if (label_w <= 0 || label_h <= 0 || view_w <= 0 || view_h <= 0 ||
        img_x1 <= img_x0 || img_y1 <= img_y0) {
        return false;
    }
    const int half = FINDER_LOCK_BRACKET_HALF_PX;
    const int gap = FINDER_LOCK_LABEL_GAP_PX;
    const int cand[4][2] = {
        {target_x + half + gap, target_y - label_h / 2},            /* right */
        {target_x - half - gap - label_w, target_y - label_h / 2},  /* left */
        {target_x - label_w / 2, target_y - half - gap - label_h},  /* above */
        {target_x - label_w / 2, target_y + half + gap},            /* below */
    };
    for (int i = 0; i < 4; i++) {
        int x = cand[i][0];
        int y = cand[i][1];
        if (x < img_x0 || y < img_y0 ||
            x + label_w > img_x1 || y + label_h > img_y1 ||
            x < 0 || y < 0 ||
            x + label_w > view_w || y + label_h > view_h) {
            continue;
        }
        if (out_x != NULL) *out_x = x;
        if (out_y != NULL) *out_y = y;
        return true;
    }
    return false;
}

int finder_lock_hit_test(const finder_lock_hit_target_t *items, int count,
                         float x, float y, float touch_radius,
                         int *out_indices, int out_cap)
{
    if (items == NULL || count <= 0 || out_indices == NULL || out_cap <= 0 ||
        !isfinite(x) || !isfinite(y) || !isfinite(touch_radius) ||
        touch_radius <= 0.0f) {
        return 0;
    }
    if (count > 64) {
        count = 64;
    }
    int written = 0;
    /* 1. Explicit label hits win over marker proximity. */
    for (int i = 0; i < count && written < out_cap; i++) {
        const finder_lock_hit_target_t *t = &items[i];
        if (!t->has_label || t->label_w <= 0.0f || t->label_h <= 0.0f) {
            continue;
        }
        if (x >= t->label_x - FINDER_LOCK_LABEL_HIT_PAD_PX &&
            x <= t->label_x + t->label_w + FINDER_LOCK_LABEL_HIT_PAD_PX &&
            y >= t->label_y - FINDER_LOCK_LABEL_HIT_PAD_PX &&
            y <= t->label_y + t->label_h + FINDER_LOCK_LABEL_HIT_PAD_PX) {
            out_indices[written++] = i;
        }
    }
    if (written > 0) {
        return written;
    }
    /* 2. Nearby markers within the enlarged touch radius, nearest first. */
    float best_dist[64];
    int cand[64];
    int cand_n = 0;
    float r2 = touch_radius * touch_radius;
    for (int i = 0; i < count; i++) {
        const finder_lock_hit_target_t *t = &items[i];
        if (!t->has_marker) {
            continue;
        }
        float dx = x - t->marker_x;
        float dy = y - t->marker_y;
        float d2 = dx * dx + dy * dy;
        if (d2 > r2) {
            continue;
        }
        cand[cand_n] = i;
        best_dist[cand_n] = d2;
        cand_n++;
    }
    for (int i = 1; i < cand_n; i++) {
        int ki = cand[i];
        float kd = best_dist[i];
        int j = i - 1;
        while (j >= 0 && (best_dist[j] > kd ||
                          (best_dist[j] == kd && cand[j] > ki))) {
            cand[j + 1] = cand[j];
            best_dist[j + 1] = best_dist[j];
            j--;
        }
        cand[j + 1] = ki;
        best_dist[j + 1] = kd;
    }
    for (int i = 0; i < cand_n && written < out_cap; i++) {
        out_indices[written++] = cand[i];
    }
    return written;
}
