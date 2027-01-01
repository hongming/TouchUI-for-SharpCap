#include "finder_image_transform.h"

#include <stddef.h>
#include <string.h>

#include "finder_red_preview.h"

static bool positive_int(int value)
{
    return value > 0;
}

bool finder_image_transform_identity(const finder_orientation_t *orient)
{
    return orient != NULL && orient->rotation == 0u &&
           !orient->flip_h && !orient->flip_v;
}

static uint16_t red_pixel(uint16_t pixel, uint8_t gain_percent, uint32_t gain8)
{
    uint8_t lum = finder_red_luminance_rgb565(pixel);
    if (gain_percent < 100u) {
        lum = (uint8_t)(((uint32_t)lum * gain8 + 127u) >> 8);
    }
    uint16_t r5 = (uint16_t)((uint32_t)lum >> 3);
    return (uint16_t)(r5 << 11);
}

void finder_transform_rgb565(const uint16_t *src, int src_w, int src_h,
                             uint16_t *dst, const finder_orientation_t *orient,
                             uint8_t red_gain_percent)
{
    if (src == NULL || dst == NULL || !positive_int(src_w) || !positive_int(src_h) ||
        !finder_orient_valid(orient)) {
        return;
    }
    if (red_gain_percent > 100u) {
        red_gain_percent = 100u;
    }
    int out_w = 0, out_h = 0;
    finder_orient_dims(src_w, src_h, orient, &out_w, &out_h);
    if (out_w <= 0 || out_h <= 0) {
        return;
    }
    bool red = red_gain_percent > 0u;
    uint32_t gain8 = ((uint32_t)red_gain_percent * 255u + 50u) / 100u;
    /* Fast path for identity/no-red: a straight copy.  Identity+red still
     * goes through the same single pass below (read src, write red dst). */
    if (!red && finder_image_transform_identity(orient)) {
        memcpy(dst, src, (size_t)src_w * (size_t)src_h * sizeof(uint16_t));
        return;
    }
    bool identity = finder_image_transform_identity(orient);
    for (int sy = 0; sy < src_h; sy++) {
        int y1 = orient->flip_v ? (src_h - 1 - sy) : sy;
        for (int sx = 0; sx < src_w; sx++) {
            uint16_t pixel = src[sy * src_w + sx];
            if (red) {
                pixel = red_pixel(pixel, red_gain_percent, gain8);
            }
            int x1 = orient->flip_h ? (src_w - 1 - sx) : sx;
            int dx, dy;
            if (identity) {
                dx = sx;
                dy = sy;
            } else {
                switch (orient->rotation) {
                case 1u:
                    dx = src_h - 1 - y1;
                    dy = x1;
                    break;
                case 2u:
                    dx = src_w - 1 - x1;
                    dy = src_h - 1 - y1;
                    break;
                case 3u:
                    dx = y1;
                    dy = src_w - 1 - x1;
                    break;
                case 0u:
                default:
                    dx = x1;
                    dy = y1;
                    break;
                }
            }
            dst[dy * out_w + dx] = pixel;
        }
    }
}
