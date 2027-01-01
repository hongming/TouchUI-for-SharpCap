#include "finder_coords.h"

#include <math.h>
#include <stddef.h>

static bool positive(float value)
{
    return isfinite(value) && value > 0.0f;
}

void finder_coords_compute(const finder_view_t *view, finder_transform_t *out)
{
    if (out == NULL) {
        return;
    }
    out->valid = false;
    out->fit_scale = 0.0f;
    out->scale = 0.0f;
    out->img_left = 0.0f;
    out->img_top = 0.0f;
    out->view_cx = 0.0f;
    out->view_cy = 0.0f;
    if (view == NULL) {
        return;
    }
    out->view_cx = view->view_x + view->view_w * 0.5f;
    out->view_cy = view->view_y + view->view_h * 0.5f;
    if (!positive(view->img_w) || !positive(view->img_h) ||
        !positive(view->view_w) || !positive(view->view_h) ||
        !positive(view->zoom)) {
        return;
    }
    float fit_w = view->view_w / view->img_w;
    float fit_h = view->view_h / view->img_h;
    out->fit_scale = fit_w < fit_h ? fit_w : fit_h;
    out->scale = out->fit_scale * view->zoom;
    if (!positive(out->scale)) {
        return;
    }
    /* Contain fit with black bars + zoom around the image centre + pan. */
    out->img_left = out->view_cx + view->pan_x - view->img_w * out->scale * 0.5f;
    out->img_top = out->view_cy + view->pan_y - view->img_h * out->scale * 0.5f;
    out->valid = true;
}

void finder_coords_clamp_pan(const finder_view_t *view, float *pan_x, float *pan_y)
{
    if (view == NULL || pan_x == NULL || pan_y == NULL) {
        return;
    }
    finder_transform_t tr;
    finder_coords_compute(view, &tr);
    if (!tr.valid) {
        *pan_x = 0.0f;
        *pan_y = 0.0f;
        return;
    }
    float half_w = view->img_w * tr.scale * 0.5f;
    float half_h = view->img_h * tr.scale * 0.5f;
    float max_x = half_w - view->view_w * 0.5f;
    float max_y = half_h - view->view_h * 0.5f;
    if (max_x < 0.0f) max_x = 0.0f;
    if (max_y < 0.0f) max_y = 0.0f;
    if (*pan_x > max_x) *pan_x = max_x;
    if (*pan_x < -max_x) *pan_x = -max_x;
    if (*pan_y > max_y) *pan_y = max_y;
    if (*pan_y < -max_y) *pan_y = -max_y;
}

static bool orientation_from_view(const finder_view_t *view,
                                  finder_orientation_t *out)
{
    if (view == NULL || out == NULL || !positive(view->img_w) ||
        !positive(view->img_h) || view->orientation_rotation > 3u) {
        return false;
    }
    out->rotation = view->orientation_rotation;
    out->flip_h = view->orientation_flip_h;
    out->flip_v = view->orientation_flip_v;
    return true;
}

/* Source (un-oriented) decoded image dimensions recovered from oriented
 * buffer dimensions + rotation.  Rotation by 90/270 swaps width/height. */
static bool source_image_dims(const finder_view_t *view, float *src_w, float *src_h)
{
    if (src_w == NULL || src_h == NULL || !orientation_from_view(view, &(finder_orientation_t){0})) {
        return false;
    }
    if ((view->orientation_rotation & 1u) != 0u) {
        *src_w = view->img_h;
        *src_h = view->img_w;
    } else {
        *src_w = view->img_w;
        *src_h = view->img_h;
    }
    return positive(*src_w) && positive(*src_h);
}

bool finder_coords_frame_to_image(const finder_view_t *view, float fx, float fy,
                                  float *ix, float *iy)
{
    if (view == NULL || ix == NULL || iy == NULL ||
        !positive(view->frame_w) || !positive(view->frame_h)) {
        return false;
    }
    finder_orientation_t orient;
    float src_w = 0.0f, src_h = 0.0f;
    if (!orientation_from_view(view, &orient) || !source_image_dims(view, &src_w, &src_h)) {
        return false;
    }
    float u = fx * (src_w / view->frame_w);
    float v = fy * (src_h / view->frame_h);
    return finder_orient_point(&orient, src_w, src_h, u, v, ix, iy);
}

bool finder_coords_image_to_frame(const finder_view_t *view, float ix, float iy,
                                  float *fx, float *fy)
{
    if (view == NULL || fx == NULL || fy == NULL ||
        !positive(view->frame_w) || !positive(view->frame_h)) {
        return false;
    }
    finder_orientation_t orient;
    float src_w = 0.0f, src_h = 0.0f;
    if (!orientation_from_view(view, &orient) || !source_image_dims(view, &src_w, &src_h)) {
        return false;
    }
    float u = 0.0f, v = 0.0f;
    if (!finder_orient_point_inverse(&orient, src_w, src_h, ix, iy, &u, &v)) {
        return false;
    }
    *fx = u * (view->frame_w / src_w);
    *fy = v * (view->frame_h / src_h);
    return true;
}

bool finder_coords_image_to_screen(const finder_view_t *view,
                                   const finder_transform_t *tr,
                                   float ix, float iy, float *sx, float *sy)
{
    if (view == NULL || tr == NULL || sx == NULL || sy == NULL || !tr->valid) {
        return false;
    }
    *sx = tr->img_left + ix * tr->scale;
    *sy = tr->img_top + iy * tr->scale;
    return true;
}

bool finder_coords_screen_to_image(const finder_view_t *view,
                                   const finder_transform_t *tr,
                                   float sx, float sy, float *ix, float *iy)
{
    (void)view;
    if (tr == NULL || ix == NULL || iy == NULL || !tr->valid ||
        !positive(tr->scale)) {
        return false;
    }
    *ix = (sx - tr->img_left) / tr->scale;
    *iy = (sy - tr->img_top) / tr->scale;
    return true;
}

bool finder_coords_frame_to_screen(const finder_view_t *view,
                                   const finder_transform_t *tr,
                                   float fx, float fy, float *sx, float *sy)
{
    float ix = 0.0f, iy = 0.0f;
    if (!finder_coords_frame_to_image(view, fx, fy, &ix, &iy)) {
        return false;
    }
    return finder_coords_image_to_screen(view, tr, ix, iy, sx, sy);
}

bool finder_coords_screen_to_frame(const finder_view_t *view,
                                   const finder_transform_t *tr,
                                   float sx, float sy, float *fx, float *fy)
{
    float ix = 0.0f, iy = 0.0f;
    if (!finder_coords_screen_to_image(view, tr, sx, sy, &ix, &iy)) {
        return false;
    }
    return finder_coords_image_to_frame(view, ix, iy, fx, fy);
}

bool finder_coords_raw_to_frame(const finder_camera_geometry_t *geom,
                                float raw_x, float raw_y,
                                float *frame_x, float *frame_y)
{
    if (geom == NULL || frame_x == NULL || frame_y == NULL ||
        !positive(geom->binning) || geom->roi_w < 0.0f || geom->roi_h < 0.0f) {
        return false;
    }
    *frame_x = (raw_x - geom->roi_x) / geom->binning;
    *frame_y = (raw_y - geom->roi_y) / geom->binning;
    return true;
}

bool finder_coords_frame_to_raw(const finder_camera_geometry_t *geom,
                                float frame_x, float frame_y,
                                float *raw_x, float *raw_y)
{
    if (geom == NULL || raw_x == NULL || raw_y == NULL ||
        !positive(geom->binning)) {
        return false;
    }
    *raw_x = frame_x * geom->binning + geom->roi_x;
    *raw_y = frame_y * geom->binning + geom->roi_y;
    return true;
}

void finder_coords_optical_axis(const finder_view_t *view,
                                float *frame_x, float *frame_y)
{
    if (frame_x == NULL || frame_y == NULL) {
        return;
    }
    if (view != NULL && view->optical_axis_set) {
        *frame_x = view->optical_axis_x;
        *frame_y = view->optical_axis_y;
        return;
    }
    if (view != NULL) {
        *frame_x = view->frame_w * 0.5f;
        *frame_y = view->frame_h * 0.5f;
    } else {
        *frame_x = 0.0f;
        *frame_y = 0.0f;
    }
}
