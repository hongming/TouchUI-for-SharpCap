#include "finder_reticle.h"

#include <math.h>
#include <stddef.h>

/* All values are diameters except radius_deg/radius_arcmin. */
static const finder_reticle_ring_spec_t k_telrad_rings[FINDER_RETICLE_MAX_RINGS] = {
    {0.5f, 0.25f, 15.0f, "0.5\xC2\xB0"},
    {2.0f, 1.0f, 60.0f, "2\xC2\xB0"},
    {4.0f, 2.0f, 120.0f, "4\xC2\xB0"},
};

static const finder_reticle_ring_spec_t k_precision_rings[FINDER_RETICLE_MAX_RINGS] = {
    {0.25f, 0.125f, 7.5f, "0.25\xC2\xB0"},
    {0.5f, 0.25f, 15.0f, "0.5\xC2\xB0"},
    {1.0f, 0.5f, 30.0f, "1\xC2\xB0"},
};

const finder_reticle_ring_spec_t *finder_reticle_ring_specs(uint8_t mode, int *count)
{
    if (count != NULL) {
        *count = 0;
    }
    if (mode == FINDER_PREFS_RETICLE_TELRAD) {
        if (count != NULL) *count = FINDER_RETICLE_MAX_RINGS;
        return k_telrad_rings;
    }
    if (mode == FINDER_PREFS_RETICLE_PRECISION) {
        if (count != NULL) *count = FINDER_RETICLE_MAX_RINGS;
        return k_precision_rings;
    }
    return NULL;
}

float finder_reticle_radius_px(float diameter_deg, float arcsec_per_px)
{
    if (!isfinite(diameter_deg) || diameter_deg <= 0.0f ||
        !isfinite(arcsec_per_px) || arcsec_per_px <= 0.0f) {
        return 0.0f;
    }
    /* diameter (deg) -> arcsec -> pixels, then half for radius. */
    float radius = (diameter_deg * 3600.0f) / (2.0f * arcsec_per_px);
    return isfinite(radius) && radius > 0.0f ? radius : 0.0f;
}

int finder_reticle_sample_count(float radius_px)
{
    if (!isfinite(radius_px) || radius_px <= 0.0f) {
        return 0;
    }
    int samples;
    if (radius_px <= 140.0f) {
        samples = 48;
    } else if (radius_px <= 360.0f) {
        samples = 64;
    } else {
        samples = 96;
    }
    if (samples > FINDER_RETICLE_DEFAULT_SAMPLES) {
        samples = FINDER_RETICLE_DEFAULT_SAMPLES;
    }
    return samples;
}

int finder_reticle_circle_points(float center_x, float center_y, float radius_px,
                                 int samples, float *out_x, float *out_y, int cap)
{
    if (!isfinite(center_x) || !isfinite(center_y) ||
        !isfinite(radius_px) || radius_px <= 0.0f ||
        out_x == NULL || out_y == NULL ||
        samples < 3 || cap < samples) {
        return 0;
    }
    const float two_pi = 6.28318530717958647692f;
    for (int i = 0; i < samples; i++) {
        float angle = two_pi * (float)i / (float)samples;
        out_x[i] = center_x + radius_px * cosf(angle);
        out_y[i] = center_y + radius_px * sinf(angle);
    }
    return samples;
}

bool finder_reticle_label_box(int anchor_x, int anchor_y,
                              int label_w, int label_h,
                              int img_x0, int img_y0, int img_x1, int img_y1,
                              int view_w, int view_h,
                              int *out_x, int *out_y)
{
    if (label_w <= 0 || label_h <= 0 || view_w <= 0 || view_h <= 0 ||
        img_x1 <= img_x0 || img_y1 <= img_y0) {
        return false;
    }
    int px = anchor_x + 4;
    int py = anchor_y - label_h - 2;
    if (px < img_x0 || py < img_y0 ||
        px + label_w > img_x1 || py + label_h > img_y1 ||
        px < 0 || py < 0 ||
        px + label_w > view_w || py + label_h > view_h) {
        return false;
    }
    if (out_x != NULL) *out_x = px;
    if (out_y != NULL) *out_y = py;
    return true;
}

bool finder_reticle_rects_overlap(int ax, int ay, int aw, int ah,
                                  int bx, int by, int bw, int bh)
{
    if (aw <= 0 || ah <= 0 || bw <= 0 || bh <= 0) {
        return false;
    }
    return !(ax + aw <= bx || ax >= bx + bw ||
             ay + ah <= by || ay >= by + bh);
}
