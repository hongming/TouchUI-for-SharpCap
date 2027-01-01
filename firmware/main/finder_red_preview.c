#include "finder_red_preview.h"

uint8_t finder_red_luminance_rgb565(uint16_t pixel)
{
    uint32_t r5 = (uint32_t)((pixel >> 11) & 0x1Fu);
    uint32_t g6 = (uint32_t)((pixel >> 5) & 0x3Fu);
    uint32_t b5 = (uint32_t)(pixel & 0x1Fu);
    /* Rec.601 weights expanded from 5/6-bit channels; sums to <= 255. */
    uint32_t lum = (r5 * 629u + g6 * 608u + b5 * 240u) >> 8;
    return (uint8_t)(lum > 255u ? 255u : lum);
}

void finder_red_convert_rgb565(uint16_t *pixels, size_t count, uint8_t gain_percent)
{
    if (pixels == NULL || count == 0) {
        return;
    }
    if (gain_percent > 100u) {
        gain_percent = 100u;
    }
    uint32_t gain8 = ((uint32_t)gain_percent * 255u + 50u) / 100u;
    for (size_t i = 0; i < count; i++) {
        uint8_t lum = finder_red_luminance_rgb565(pixels[i]);
        if (gain_percent < 100u) {
            lum = (uint8_t)(((uint32_t)lum * gain8 + 127u) >> 8);
        }
        uint16_t r5 = (uint16_t)((uint32_t)lum >> 3);
        pixels[i] = (uint16_t)(r5 << 11); /* G=0, B=0: red monochrome */
    }
}
