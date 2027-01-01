#include "finder_fov.h"

#include <math.h>
#include <stddef.h>

static bool positive(float value)
{
    return isfinite(value) && value > 0.0f;
}

static bool map_frame_to_local(const finder_view_t *view,
                               const finder_transform_t *tr,
                               float fx, float fy, float *lx, float *ly)
{
    float sx = 0.0f, sy = 0.0f;
    if (!finder_coords_frame_to_screen(view, tr, fx, fy, &sx, &sy)) {
        return false;
    }
    *lx = sx - view->view_x;
    *ly = sy - view->view_y;
    return true;
}

static bool visible_clip_rect(const finder_view_t *view,
                              const finder_transform_t *tr,
                              float *xmin, float *ymin, float *xmax, float *ymax)
{
    if (view == NULL || tr == NULL || !tr->valid ||
        !positive(view->img_w) || !positive(view->img_h) ||
        !positive(tr->scale) || !positive(view->view_w) || !positive(view->view_h)) {
        return false;
    }
    float ix0 = tr->img_left - view->view_x;
    float iy0 = tr->img_top - view->view_y;
    float ix1 = ix0 + view->img_w * tr->scale;
    float iy1 = iy0 + view->img_h * tr->scale;
    float x0 = ix0 > 0.0f ? ix0 : 0.0f;
    float y0 = iy0 > 0.0f ? iy0 : 0.0f;
    float x1 = ix1 < view->view_w ? ix1 : view->view_w;
    float y1 = iy1 < view->view_h ? iy1 : view->view_h;
    if (!(x1 > x0 + 0.001f) || !(y1 > y0 + 0.001f)) {
        return false;
    }
    *xmin = x0;
    *ymin = y0;
    *xmax = x1;
    *ymax = y1;
    return true;
}

static bool clip_segment(float *x1, float *y1, float *x2, float *y2,
                         float xmin, float ymin, float xmax, float ymax)
{
    float dx = *x2 - *x1;
    float dy = *y2 - *y1;
    float t0 = 0.0f, t1 = 1.0f;
    float p[4] = {-dx, dx, -dy, dy};
    float q[4] = {*x1 - xmin, xmax - *x1, *y1 - ymin, ymax - *y1};
    for (int i = 0; i < 4; i++) {
        if (fabsf(p[i]) < 1e-9f) {
            if (q[i] < 0.0f) {
                return false;
            }
        } else {
            float r = q[i] / p[i];
            if (p[i] < 0.0f) {
                if (r > t1) return false;
                if (r > t0) t0 = r;
            } else {
                if (r < t0) return false;
                if (r < t1) t1 = r;
            }
        }
    }
    if (t1 < t0) {
        return false;
    }
    float ox = *x1, oy = *y1;
    *x1 = ox + t0 * dx;
    *y1 = oy + t0 * dy;
    *x2 = ox + t1 * dx;
    *y2 = oy + t1 * dy;
    return true;
}

int finder_fov_polyline_to_screen(const finder_view_t *view,
                                  const finder_transform_t *tr,
                                  const float *frame_x, const float *frame_y,
                                  int count,
                                  finder_fov_segment_t *out, int out_cap,
                                  bool *any_visible, bool *exceeds_frame)
{
    if (any_visible != NULL) *any_visible = false;
    if (exceeds_frame != NULL) *exceeds_frame = false;
    if (view == NULL || tr == NULL || frame_x == NULL || frame_y == NULL ||
        out == NULL || out_cap <= 0 || count < 2) {
        return 0;
    }
    float xmin = 0.0f, ymin = 0.0f, xmax = 0.0f, ymax = 0.0f;
    bool clip_ok = visible_clip_rect(view, tr, &xmin, &ymin, &xmax, &ymax);
    bool exceeds = false;
    float first_x = 0.0f, first_y = 0.0f;
    float prev_x = 0.0f, prev_y = 0.0f;
    bool have_prev = false;
    int written = 0;
    for (int i = 0; i <= count; i++) {
        int idx = (i == count) ? 0 : i;
        float fx = frame_x[idx], fy = frame_y[idx];
        if (!isfinite(fx) || !isfinite(fy)) {
            return 0;
        }
        if (fx < -0.01f || fy < -0.01f ||
            fx > view->frame_w + 0.01f || fy > view->frame_h + 0.01f) {
            exceeds = true;
        }
        if (!clip_ok) {
            continue;
        }
        float lx = 0.0f, ly = 0.0f;
        if (!map_frame_to_local(view, tr, fx, fy, &lx, &ly)) {
            return 0;
        }
        if (i == 0) {
            first_x = lx;
            first_y = ly;
        } else {
            float x1 = prev_x, y1 = prev_y, x2 = lx, y2 = ly;
            if (clip_segment(&x1, &y1, &x2, &y2, xmin, ymin, xmax, ymax)) {
                float len2 = (x2 - x1) * (x2 - x1) + (y2 - y1) * (y2 - y1);
                if (len2 > 1e-7f && written < out_cap) {
                    out[written].x1 = x1;
                    out[written].y1 = y1;
                    out[written].x2 = x2;
                    out[written].y2 = y2;
                    written++;
                }
            }
        }
        prev_x = lx;
        prev_y = ly;
        have_prev = true;
    }
    (void)first_x;
    (void)first_y;
    (void)have_prev;
    if (exceeds_frame != NULL) *exceeds_frame = exceeds;
    if (any_visible != NULL) *any_visible = (written > 0);
    return written;
}

int finder_fov_arrow_segments(const finder_view_t *view,
                              const finder_transform_t *tr,
                              float center_fx, float center_fy,
                              float dir_dx, float dir_dy,
                              finder_fov_segment_t *out, int out_cap,
                              bool *tip_visible, float *tip_x, float *tip_y)
{
    if (tip_visible != NULL) *tip_visible = false;
    if (tip_x != NULL) *tip_x = 0.0f;
    if (tip_y != NULL) *tip_y = 0.0f;
    if (view == NULL || tr == NULL || out == NULL || out_cap < 3 ||
        !isfinite(center_fx) || !isfinite(center_fy) ||
        !isfinite(dir_dx) || !isfinite(dir_dy)) {
        return 0;
    }
    float xmin = 0.0f, ymin = 0.0f, xmax = 0.0f, ymax = 0.0f;
    if (!visible_clip_rect(view, tr, &xmin, &ymin, &xmax, &ymax)) {
        return 0;
    }
    float dlen = sqrtf(dir_dx * dir_dx + dir_dy * dir_dy);
    if (!(dlen > 1e-9f)) {
        return 0;
    }
    float ux = dir_dx / dlen, uy = dir_dy / dlen;
    float cx = 0.0f, cy = 0.0f;
    float qx = 0.0f, qy = 0.0f;
    if (!map_frame_to_local(view, tr, center_fx, center_fy, &cx, &cy) ||
        !map_frame_to_local(view, tr, center_fx + ux, center_fy + uy, &qx, &qy)) {
        return 0;
    }
    float vx = qx - cx, vy = qy - cy;
    float vlen = sqrtf(vx * vx + vy * vy);
    if (!(vlen > 1e-9f)) {
        return 0;
    }
    vx /= vlen;
    vy /= vlen;
    float tipx = cx + vx * FINDER_FOV_ARROW_LENGTH_PX;
    float tipy = cy + vy * FINDER_FOV_ARROW_LENGTH_PX;
    if (cx < xmin || cx > xmax || cy < ymin || cy > ymax ||
        tipx < xmin || tipx > xmax || tipy < ymin || tipy > ymax) {
        return 0;
    }
    float head = FINDER_FOV_ARROW_HEAD_PX;
    float bx = tipx - vx * head;
    float by = tipy - vy * head;
    float px = -vy * head * 0.55f;
    float py = vx * head * 0.55f;
    out[0].x1 = cx; out[0].y1 = cy; out[0].x2 = tipx; out[0].y2 = tipy;
    out[1].x1 = tipx; out[1].y1 = tipy; out[1].x2 = bx + px; out[1].y2 = by + py;
    out[2].x1 = tipx; out[2].y1 = tipy; out[2].x2 = bx - px; out[2].y2 = by - py;
    if (tip_visible != NULL) *tip_visible = true;
    if (tip_x != NULL) *tip_x = tipx;
    if (tip_y != NULL) *tip_y = tipy;
    return 3;
}
