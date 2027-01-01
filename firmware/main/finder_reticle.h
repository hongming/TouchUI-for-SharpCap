/* Phase 07R fixed angular reticle geometry (Telrad-like reference rings).
 *
 * Pure geometry/math helper: ring diameters are true sky angles in degrees,
 * never screen-pixel decorations.  Callers convert a ring to camera-frame
 * pixels with radius_px = diameter_deg * 3600 / (2 * arcsec_per_px), sample
 * it around the calibrated optical axis, then project/clip through the
 * existing unified finder_coords + finder_fov pipeline.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "finder_prefs_core.h"

#define FINDER_RETICLE_MAX_RINGS 3
#define FINDER_RETICLE_DEFAULT_SAMPLES 128

typedef struct {
    float diameter_deg;   /* authoritative circle diameter in sky degrees */
    float radius_deg;     /* diameter_deg / 2 */
    float radius_arcmin;  /* radius_deg * 60 */
    const char *label;    /* short diameter label, e.g. "0.5°" */
} finder_reticle_ring_spec_t;

/* Ring specs for TELRAD / PRECISION modes (inner to outer, fixed order).
 * Returns NULL and *count=0 for OFF/CROSSHAIR/invalid modes. */
const finder_reticle_ring_spec_t *finder_reticle_ring_specs(uint8_t mode, int *count);

/* Camera-frame pixel radius for a sky-angle diameter at arcsec/pixel. */
float finder_reticle_radius_px(float diameter_deg, float arcsec_per_px);

/* Adaptive polyline sample count for a projected ring radius in pixels.
 * Keeps chord sagitta small (well below 1 px) while avoiding the old fixed
 * 128-segment cost for every ring on every zoom/pan frame.  Returns 0 for an
 * invalid radius and never exceeds FINDER_RETICLE_DEFAULT_SAMPLES. */
int finder_reticle_sample_count(float radius_px);

/* Sample a closed circle around (center_x, center_y) in camera-frame pixels.
 * Writes exactly `samples` points when inputs are valid; returns the number
 * written, or 0 on invalid inputs/buffer too small. */
int finder_reticle_circle_points(float center_x, float center_y, float radius_px,
                                 int samples, float *out_x, float *out_y, int cap);

/* Place a small diameter label near a ring anchor.  The label box is fully
 * inside both the visible image rectangle [img_x0,img_x1]x[img_y0,img_y1]
 * (preview-local, clamped to the viewport) and the viewport [0,view_w]x
 * [0,view_h]; returns false when it would leave the image (e.g. black bars,
 * status bar, dock) and must be hidden. */
bool finder_reticle_label_box(int anchor_x, int anchor_y,
                              int label_w, int label_h,
                              int img_x0, int img_y0, int img_x1, int img_y1,
                              int view_w, int view_h,
                              int *out_x, int *out_y);

/* Axis-aligned rectangle overlap test used to hide lower-priority labels. */
bool finder_reticle_rects_overlap(int ax, int ay, int aw, int ah,
                                  int bx, int by, int bw, int bh);
