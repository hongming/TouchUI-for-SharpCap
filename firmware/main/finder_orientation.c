#include "finder_orientation.h"

#include <math.h>
#include <stddef.h>

static bool positive_int(int value)
{
    return value > 0;
}

bool finder_orient_valid(const finder_orientation_t *orient)
{
    return orient != NULL && orient->rotation <= 3u;
}

void finder_orient_dims(int src_w, int src_h, const finder_orientation_t *orient,
                        int *out_w, int *out_h)
{
    int w = 0, h = 0;
    if (positive_int(src_w) && positive_int(src_h) && finder_orient_valid(orient)) {
        if ((orient->rotation & 1u) != 0u) {
            w = src_h;
            h = src_w;
        } else {
            w = src_w;
            h = src_h;
        }
    }
    if (out_w != NULL) *out_w = w;
    if (out_h != NULL) *out_h = h;
}

bool finder_orient_point(const finder_orientation_t *orient,
                         float src_w, float src_h, float u, float v,
                         float *x, float *y)
{
    if (x == NULL || y == NULL || !isfinite(u) || !isfinite(v) ||
        !(src_w > 0.0f) || !(src_h > 0.0f) || !isfinite(src_w) || !isfinite(src_h) ||
        !finder_orient_valid(orient)) {
        return false;
    }
    float x1 = orient->flip_h ? src_w - u : u;
    float y1 = orient->flip_v ? src_h - v : v;
    switch (orient->rotation) {
    case 1u:
        *x = src_h - y1;
        *y = x1;
        break;
    case 2u:
        *x = src_w - x1;
        *y = src_h - y1;
        break;
    case 3u:
        *x = y1;
        *y = src_w - x1;
        break;
    case 0u:
    default:
        *x = x1;
        *y = y1;
        break;
    }
    return isfinite(*x) && isfinite(*y);
}

bool finder_orient_point_inverse(const finder_orientation_t *orient,
                                 float src_w, float src_h, float x, float y,
                                 float *u, float *v)
{
    if (u == NULL || v == NULL || !isfinite(x) || !isfinite(y) ||
        !(src_w > 0.0f) || !(src_h > 0.0f) || !isfinite(src_w) || !isfinite(src_h) ||
        !finder_orient_valid(orient)) {
        return false;
    }
    float x1 = 0.0f, y1 = 0.0f;
    switch (orient->rotation) {
    case 1u:
        x1 = y;
        y1 = src_h - x;
        break;
    case 2u:
        x1 = src_w - x;
        y1 = src_h - y;
        break;
    case 3u:
        x1 = src_w - y;
        y1 = x;
        break;
    case 0u:
    default:
        x1 = x;
        y1 = y;
        break;
    }
    *u = orient->flip_h ? src_w - x1 : x1;
    *v = orient->flip_v ? src_h - y1 : y1;
    return isfinite(*u) && isfinite(*v);
}

void finder_orient_rgb565(const uint16_t *src, int src_w, int src_h,
                          uint16_t *dst, const finder_orientation_t *orient)
{
    if (src == NULL || dst == NULL || !positive_int(src_w) || !positive_int(src_h) ||
        !finder_orient_valid(orient)) {
        return;
    }
    int out_w = 0, out_h = 0;
    finder_orient_dims(src_w, src_h, orient, &out_w, &out_h);
    for (int sy = 0; sy < src_h; sy++) {
        int y1 = orient->flip_v ? (src_h - 1 - sy) : sy;
        for (int sx = 0; sx < src_w; sx++) {
            int x1 = orient->flip_h ? (src_w - 1 - sx) : sx;
            int dx, dy;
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
            dst[dy * out_w + dx] = src[sy * src_w + sx];
        }
    }
}
