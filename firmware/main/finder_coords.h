/* Unified coordinate pipeline for the TouchUI Finder preview.
 *
 * Stage separation (Phase 04):
 *   1. Camera raw sensor pixel
 *   2. ROI + Binning -> camera frame pixel (SharpCap frame / solve mapping space)
 *   3. Preview JPEG pixel (scaled/cropped by the Gateway preview exporter)
 *   4. View fit (contain + black bars), user Zoom / Pan
 *   5. Final screen coordinate
 *
 * Overlay targets from sky.annotation.targets are already in stage 2
 * (camera frame pixels).  The optical axis lives in stage 2 as well; by
 * default it is the frame centre.  Phase 06 calibration will replace it by
 * setting optical_axis_set/x/y, without changing the renderer or transforms.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "finder_orientation.h"

typedef struct {
    float frame_w, frame_h;  /* stage 2: post-ROI/Binning camera frame pixels */
    float img_w, img_h;      /* stage 3: decoded preview JPEG pixels */
    float view_x, view_y;    /* preview viewport origin in screen coordinates */
    float view_w, view_h;    /* preview viewport size */
    float zoom;              /* user zoom (1x..4x) */
    float pan_x, pan_y;      /* user pan in screen pixels */
    /* Phase 06 seam: when optical_axis_set is true, this frame pixel is the
     * calibrated optical axis.  Otherwise the frame centre is used. */
    bool optical_axis_set;
    float optical_axis_x, optical_axis_y;
    /* Phase 07 display-only orientation.  img_w/img_h are the oriented
     * (rotated/flipped) decoded buffer dimensions; camera frame coordinates
     * remain un-oriented.  stage 2 <-> stage 3 includes this transform so the
     * image, reticle, calibration marker, overlay, FOV and taps all stay
     * aligned. */
    uint8_t orientation_rotation; /* 0..3 => 0/90/180/270 CW */
    bool orientation_flip_h;
    bool orientation_flip_v;
} finder_view_t;

typedef struct {
    float fit_scale;         /* contain fit of image into viewport (no zoom) */
    float scale;             /* fit_scale * zoom */
    float img_left, img_top; /* visual top-left of the scaled image (screen coords) */
    float view_cx, view_cy;  /* viewport centre in screen coords */
    bool valid;
} finder_transform_t;

/* Camera raw <-> post-ROI/Binning frame pixel geometry.
 * roi_x/roi_y are raw sensor pixel offsets; binning divides raw pixels. */
typedef struct {
    int sensor_w, sensor_h;
    float roi_x, roi_y, roi_w, roi_h;
    float binning;
} finder_camera_geometry_t;

void finder_coords_compute(const finder_view_t *view, finder_transform_t *out);

/* Clamp a pan offset so the scaled image never exposes a gap inside the
 * viewport along that axis (if the image is smaller than the viewport on an
 * axis, pan on that axis is 0). */
void finder_coords_clamp_pan(const finder_view_t *view, float *pan_x, float *pan_y);

/* Stage 2 -> stage 3. Returns false on zero/invalid dimensions. */
bool finder_coords_frame_to_image(const finder_view_t *view, float fx, float fy,
                                  float *ix, float *iy);
bool finder_coords_image_to_frame(const finder_view_t *view, float ix, float iy,
                                  float *fx, float *fy);

/* Stage 3 -> stage 5 and inverse. */
bool finder_coords_image_to_screen(const finder_view_t *view,
                                   const finder_transform_t *tr,
                                   float ix, float iy, float *sx, float *sy);
bool finder_coords_screen_to_image(const finder_view_t *view,
                                   const finder_transform_t *tr,
                                   float sx, float sy, float *ix, float *iy);

/* Combined stage 2 -> stage 5 and inverse (used by overlay/reticle). */
bool finder_coords_frame_to_screen(const finder_view_t *view,
                                   const finder_transform_t *tr,
                                   float fx, float fy, float *sx, float *sy);
bool finder_coords_screen_to_frame(const finder_view_t *view,
                                   const finder_transform_t *tr,
                                   float sx, float sy, float *fx, float *fy);

/* Stage 1 <-> stage 2 (raw sensor pixels <-> camera frame pixels). */
bool finder_coords_raw_to_frame(const finder_camera_geometry_t *geom,
                                float raw_x, float raw_y,
                                float *frame_x, float *frame_y);
bool finder_coords_frame_to_raw(const finder_camera_geometry_t *geom,
                                float frame_x, float frame_y,
                                float *raw_x, float *raw_y);

/* Optical axis in stage 2 frame pixels (default frame centre). */
void finder_coords_optical_axis(const finder_view_t *view,
                                float *frame_x, float *frame_y);
