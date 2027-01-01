/* TouchUI Finder — local red-monochrome preview conversion (RGB565_LE).
 *
 * Pure integer conversion intended for the newly decoded PSRAM preview
 * buffer before it is handed to LVGL. Green and blue channels are zero;
 * the red channel holds the weighted luminance (0..31), preserving relative
 * brightness so dim and bright stars stay distinguishable. The source JPEG
 * and SharpCap display stretch are untouched.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>

/* Convert `count` RGB565 little-endian pixels in place. gain_percent scales
 * the red luminance (1..100); 100 keeps full red-channel range. */
void finder_red_convert_rgb565(uint16_t *pixels, size_t count, uint8_t gain_percent);

/* Luminance (0..255) of a raw RGB565 value, exposed for tests. */
uint8_t finder_red_luminance_rgb565(uint16_t pixel);
