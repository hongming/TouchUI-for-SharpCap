/* R06 native JPEG layout/crop helpers. */
#include "finder_jpeg_layout.h"

#include <string.h>

static bool align_up_u32(uint32_t value, uint32_t align, uint32_t *out)
{
    if (out == NULL || align == 0u) {
        return false;
    }
    uint64_t aligned = ((uint64_t)value + (uint64_t)align - 1u) /
                       (uint64_t)align * (uint64_t)align;
    if (aligned > 0xFFFFFFFFULL) {
        return false;
    }
    *out = (uint32_t)aligned;
    return true;
}

bool finder_jpeg_geometry(uint32_t width, uint32_t height, uint8_t sample,
                          size_t buffer_capacity, finder_jpeg_geometry_t *out)
{
    if (out == NULL || width == 0u || height == 0u || sample > FINDER_JPEG_SAMPLE_GRAY) {
        return false;
    }
    uint32_t mcu_w = 8u;
    uint32_t mcu_h = 8u;
    switch ((finder_jpeg_sample_t)sample) {
    case FINDER_JPEG_SAMPLE_444:
    case FINDER_JPEG_SAMPLE_GRAY:
        mcu_w = 8u;
        mcu_h = 8u;
        break;
    case FINDER_JPEG_SAMPLE_422:
        mcu_w = 16u;
        mcu_h = 8u;
        break;
    case FINDER_JPEG_SAMPLE_420:
        mcu_w = 16u;
        mcu_h = 16u;
        break;
    default:
        return false;
    }
    uint32_t storage_w = 0;
    uint32_t storage_h = 0;
    if (!align_up_u32(width, mcu_w, &storage_w) ||
        !align_up_u32(height, mcu_h, &storage_h)) {
        return false;
    }
    uint64_t stride = (uint64_t)storage_w * 2u;
    uint64_t storage = (uint64_t)storage_w * (uint64_t)storage_h * 2u;
    uint64_t visible = (uint64_t)width * (uint64_t)height * 2u;
    if (stride > (uint64_t)SIZE_MAX || storage > (uint64_t)SIZE_MAX ||
        visible > (uint64_t)SIZE_MAX || storage > (uint64_t)buffer_capacity ||
        visible > storage) {
        return false;
    }
    memset(out, 0, sizeof(*out));
    out->visible_w = width;
    out->visible_h = height;
    out->storage_w = storage_w;
    out->storage_h = storage_h;
    out->stride_bytes = (size_t)stride;
    out->storage_bytes = (size_t)storage;
    out->visible_bytes = (size_t)visible;
    out->needs_compact = (storage_w != width);
    return true;
}

size_t finder_jpeg_compact_rgb565(uint8_t *buffer,
                                  const finder_jpeg_geometry_t *geometry)
{
    if (buffer == NULL || geometry == NULL || geometry->visible_w == 0u ||
        geometry->visible_h == 0u || geometry->storage_w < geometry->visible_w ||
        geometry->storage_h < geometry->visible_h ||
        geometry->stride_bytes < (size_t)geometry->visible_w * 2u ||
        geometry->storage_bytes < (size_t)geometry->stride_bytes * geometry->storage_h ||
        geometry->visible_bytes != (size_t)geometry->visible_w * geometry->visible_h * 2u) {
        return 0;
    }
    if (geometry->needs_compact) {
        const size_t row_bytes = (size_t)geometry->visible_w * 2u;
        for (uint32_t y = 1u; y < geometry->visible_h; y++) {
            uint8_t *dst = buffer + (size_t)y * row_bytes;
            const uint8_t *src = buffer + (size_t)y * geometry->stride_bytes;
            memmove(dst, src, row_bytes);
        }
    }
    return geometry->visible_bytes;
}
