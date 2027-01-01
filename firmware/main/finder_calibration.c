#include "finder_calibration.h"

#include <math.h>
#include <stddef.h>

static bool positive(float value)
{
    return isfinite(value) && value > 0.0f;
}

bool finder_cal_clamp_point(float frame_w, float frame_h, float x, float y,
                            float *out_x, float *out_y)
{
    if (out_x == NULL || out_y == NULL || !positive(frame_w) || !positive(frame_h) ||
        !isfinite(x) || !isfinite(y)) {
        return false;
    }
    if (x < 0.0f) x = 0.0f;
    if (x > frame_w) x = frame_w;
    if (y < 0.0f) y = 0.0f;
    if (y > frame_h) y = frame_h;
    *out_x = x;
    *out_y = y;
    return true;
}

bool finder_cal_center(float frame_w, float frame_h, float *out_x, float *out_y)
{
    if (out_x == NULL || out_y == NULL || !positive(frame_w) || !positive(frame_h)) {
        return false;
    }
    *out_x = frame_w * 0.5f;
    *out_y = frame_h * 0.5f;
    return true;
}

bool finder_cal_select_screen(const finder_view_t *view,
                              const finder_transform_t *tr,
                              float screen_x, float screen_y,
                              float *out_frame_x, float *out_frame_y)
{
    if (view == NULL || tr == NULL || out_frame_x == NULL || out_frame_y == NULL ||
        !tr->valid || !positive(view->frame_w) || !positive(view->frame_h)) {
        return false;
    }
    float ix = 0.0f, iy = 0.0f, fx = 0.0f, fy = 0.0f;
    if (!finder_coords_screen_to_image(view, tr, screen_x, screen_y, &ix, &iy)) {
        return false;
    }
    if (ix < 0.0f || iy < 0.0f || ix > view->img_w || iy > view->img_h) {
        return false;
    }
    if (!finder_coords_image_to_frame(view, ix, iy, &fx, &fy)) {
        return false;
    }
    return finder_cal_clamp_point(view->frame_w, view->frame_h, fx, fy,
                                  out_frame_x, out_frame_y);
}

bool finder_cal_frame_to_screen(const finder_view_t *view,
                                const finder_transform_t *tr,
                                float frame_x, float frame_y,
                                float *out_screen_x, float *out_screen_y)
{
    if (view == NULL || tr == NULL || out_screen_x == NULL || out_screen_y == NULL ||
        !tr->valid || !positive(view->frame_w) || !positive(view->frame_h)) {
        return false;
    }
    float fx = 0.0f, fy = 0.0f;
    if (!finder_cal_clamp_point(view->frame_w, view->frame_h, frame_x, frame_y,
                                &fx, &fy)) {
        return false;
    }
    return finder_coords_frame_to_screen(view, tr, fx, fy,
                                         out_screen_x, out_screen_y);
}

bool finder_cal_fine_tune(float frame_w, float frame_h, float x, float y,
                          float dx, float dy, float *out_x, float *out_y)
{
    if (!isfinite(dx) || !isfinite(dy)) {
        return false;
    }
    return finder_cal_clamp_point(frame_w, frame_h, x + dx, y + dy, out_x, out_y);
}
