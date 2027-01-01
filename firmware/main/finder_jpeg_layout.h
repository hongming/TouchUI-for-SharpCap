/* R06 native JPEG layout/crop helpers (host-testable, no IDF dependency). */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef enum {
    FINDER_JPEG_SAMPLE_444 = 0,
    FINDER_JPEG_SAMPLE_422 = 1,
    FINDER_JPEG_SAMPLE_420 = 2,
    FINDER_JPEG_SAMPLE_GRAY = 3,
} finder_jpeg_sample_t;

typedef struct {
    uint32_t visible_w;
    uint32_t visible_h;
    uint32_t storage_w;      /* MCU-padded width reported/processed by driver */
    uint32_t storage_h;      /* MCU-padded height (e.g. 540 -> 544) */
    size_t stride_bytes;     /* storage_w * 2 for RGB565 */
    size_t storage_bytes;    /* padded allocation/process size */
    size_t visible_bytes;    /* tightly packed visible pixels only */
    bool needs_compact;      /* storage_w > visible_w (row repack needed) */
} finder_jpeg_geometry_t;

/* Compute native driver geometry and validate buffer capacity.
 * The native driver pads dimensions to the JPEG MCU size; the display and
 * overlays must only ever consume visible_w x visible_h pixels. */
bool finder_jpeg_geometry(uint32_t width, uint32_t height, uint8_t sample,
                          size_t buffer_capacity, finder_jpeg_geometry_t *out);

/* Repack rows in-place from padded stride to visible_w*2 and return
 * visible_bytes, or 0 on invalid arguments/geometry.  Padding rows and
 * columns are never exposed as visible image data. */
size_t finder_jpeg_compact_rgb565(uint8_t *buffer,
                                  const finder_jpeg_geometry_t *geometry);
