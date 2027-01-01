/* TouchUI Finder — Phase 06 optical-axis calibration geometry helpers (pure C).
 *
 * The calibrated optical-axis point is always stored in camera frame pixels
 * (stage 2 of finder_coords: post-ROI/Binning frame coordinates), never in
 * screen pixels.  Zoom, pan and any future pure-display rotation/mirror only
 * change the frame->screen transform; they never alter the stored point.
 */
#pragma once

#include <stdbool.h>
#include "finder_coords.h"

#define FINDER_CAL_COORD_VERSION 1
#define FINDER_CAL_FINE_STEP_FRAME 2.0f

/* Clamp a finite camera-frame point to [0, frame_w] x [0, frame_h]. */
bool finder_cal_clamp_point(float frame_w, float frame_h, float x, float y,
                            float *out_x, float *out_y);

/* Image/frame centre in camera frame pixels. */
bool finder_cal_center(float frame_w, float frame_h, float *out_x, float *out_y);

/* Convert a touch screen coordinate to a camera frame point.  Returns false
 * for touches outside the displayed image (black bars) or invalid geometry. */
bool finder_cal_select_screen(const finder_view_t *view,
                              const finder_transform_t *tr,
                              float screen_x, float screen_y,
                              float *out_frame_x, float *out_frame_y);

/* Map a calibrated/candidate camera frame point to screen coordinates. */
bool finder_cal_frame_to_screen(const finder_view_t *view,
                                const finder_transform_t *tr,
                                float frame_x, float frame_y,
                                float *out_screen_x, float *out_screen_y);

/* Move the candidate by a signed camera-frame step and clamp to the frame. */
bool finder_cal_fine_tune(float frame_w, float frame_h, float x, float y,
                          float dx, float dy, float *out_x, float *out_y);
