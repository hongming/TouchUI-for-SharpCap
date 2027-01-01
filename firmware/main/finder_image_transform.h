/* Phase 14R5: single-pass preview pixel traversal.
 *
 * Applies the optional red-monochrome conversion and the display orientation
 * transform in one read of the source buffer and one write to dst.  The
 * source buffer is never modified.  Orientation semantics match
 * finder_orient_rgb565 and red math matches finder_red_convert_rgb565.
 * red_gain_percent == 0 means no red conversion; 1..100 enables it.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "finder_orientation.h"

bool finder_image_transform_identity(const finder_orientation_t *orient);

void finder_transform_rgb565(const uint16_t *src, int src_w, int src_h,
                             uint16_t *dst, const finder_orientation_t *orient,
                             uint8_t red_gain_percent);
