/* Pure ESP32 display orientation transform (Phase 07).
 *
 * This is a local display-only transform: the SharpCap original frame and
 * saved files are never modified.  The same transform is applied to decoded
 * preview pixels and to all frame-pixel overlays/reticle/FOV/taps through
 * finder_coords.
 *
 * Semantics:
 *   - flip_h / flip_v are applied in source image space first;
 *   - rotation is then applied clockwise in 90-degree steps
 *     (0=0, 1=90, 2=180, 3=270).
 * Coordinates are continuous image-edge coordinates [0,src_w]x[0,src_h];
 * pixel buffer conversion uses the equivalent pixel-index mapping.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    uint8_t rotation;  /* 0..3 clockwise steps of 90 degrees */
    bool flip_h;
    bool flip_v;
} finder_orientation_t;

/* True when rotation is 0..3. */
bool finder_orient_valid(const finder_orientation_t *orient);

/* Output (oriented) dimensions from source image dimensions. */
void finder_orient_dims(int src_w, int src_h, const finder_orientation_t *orient,
                        int *out_w, int *out_h);

/* Source image continuous coordinates -> oriented continuous coordinates. */
bool finder_orient_point(const finder_orientation_t *orient,
                         float src_w, float src_h, float u, float v,
                         float *x, float *y);

/* Oriented continuous coordinates -> source image continuous coordinates. */
bool finder_orient_point_inverse(const finder_orientation_t *orient,
                                 float src_w, float src_h, float x, float y,
                                 float *u, float *v);

/* Transform src_w x src_h RGB565 pixels into dst with oriented dimensions.
 * A non-identity transform is a nearest-neighbour pixel permutation; callers
 * may use this for identity too (or memcpy for speed). */
void finder_orient_rgb565(const uint16_t *src, int src_w, int src_h,
                          uint16_t *dst, const finder_orientation_t *orient);
