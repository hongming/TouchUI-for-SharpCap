/* Eyepiece true-field boundary clipping and N/E direction arrows (Phase 07).
 *
 * Pure geometry helpers: boundary samples and N/E unit vectors arrive in
 * camera-frame pixels from the PC (sampled from a trusted WCS or a validated
 * pixel-scale estimate).  These helpers map them through the unified
 * finder_coords orientation/zoom/pan pipeline and clip visible arcs to the
 * displayed image rectangle inside the preview viewport.  Output segment
 * coordinates are preview-local pixels.
 */
#pragma once

#include <stdbool.h>
#include "finder_coords.h"

#define FINDER_FOV_ARROW_LENGTH_PX 34.0f
#define FINDER_FOV_ARROW_HEAD_PX   9.0f

typedef struct {
    float x1, y1, x2, y2;
} finder_fov_segment_t;

/* Clip a closed frame-pixel polygon to the visible image/viewport rectangle.
 * Returns the number of output segments (0 if nothing visible).  Sets
 * *any_visible and *exceeds_frame (true when any boundary vertex lies
 * outside the camera frame). */
int finder_fov_polyline_to_screen(const finder_view_t *view,
                                  const finder_transform_t *tr,
                                  const float *frame_x, const float *frame_y,
                                  int count,
                                  finder_fov_segment_t *out, int out_cap,
                                  bool *any_visible, bool *exceeds_frame);

/* Map a frame-space direction vector at the optical axis to a fixed-length
 * preview-local arrow (shaft + two arrowhead lines).  Returns 3 segments when
 * visible, else 0.  orientation/zoom/pan are applied through finder_coords,
 * so N/E markers follow the same display transform as the image. */
int finder_fov_arrow_segments(const finder_view_t *view,
                              const finder_transform_t *tr,
                              float center_fx, float center_fy,
                              float dir_dx, float dir_dy,
                              finder_fov_segment_t *out, int out_cap,
                              bool *tip_visible, float *tip_x, float *tip_y);
