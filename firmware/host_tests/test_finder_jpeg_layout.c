/* Host-side R06 geometry/crop tests.  No hardware JPEG decode is claimed. */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "finder_jpeg_layout.h"

static void check_geometry(void)
{
    finder_jpeg_geometry_t g;
    const size_t cap_720 = (size_t)720 * 720 * 2;
    const size_t cap_960 = (size_t)960 * 960 * 2;
    /* 720x540 YUV420: 540 is not a 16-pixel MCU multiple -> 544 storage rows. */
    assert(finder_jpeg_geometry(720, 540, FINDER_JPEG_SAMPLE_420, cap_720, &g));
    assert(g.visible_w == 720 && g.visible_h == 540);
    assert(g.storage_w == 720 && g.storage_h == 544);
    assert(g.stride_bytes == 1440);
    assert(g.storage_bytes == 720u * 544u * 2u);
    assert(g.visible_bytes == 720u * 540u * 2u);
    assert(!g.needs_compact);
    /* 960x540 YUV420: bounded by 960x960 preview scratch. */
    assert(finder_jpeg_geometry(960, 540, FINDER_JPEG_SAMPLE_420, cap_960, &g));
    assert(g.storage_w == 960 && g.storage_h == 544);
    assert(g.storage_bytes == 960u * 544u * 2u);
    /* Unaligned width requires row repack; capacity must cover padded size. */
    assert(finder_jpeg_geometry(700, 540, FINDER_JPEG_SAMPLE_420, cap_720, &g));
    assert(g.storage_w == 704 && g.storage_h == 544);
    assert(g.stride_bytes == 1408);
    assert(g.visible_bytes == 700u * 540u * 2u);
    assert(g.needs_compact);
    assert(!finder_jpeg_geometry(700, 540, FINDER_JPEG_SAMPLE_420,
                                 g.visible_bytes, &g)); /* visible bytes insufficient */
    assert(!finder_jpeg_geometry(0, 540, FINDER_JPEG_SAMPLE_420, cap_720, &g));
    assert(!finder_jpeg_geometry(720, 540, 99, cap_720, &g));
    assert(finder_jpeg_geometry(720, 540, FINDER_JPEG_SAMPLE_422, cap_720, &g));
    assert(g.storage_w == 720 && g.storage_h == 544);
    assert(finder_jpeg_geometry(720, 540, FINDER_JPEG_SAMPLE_444, cap_720, &g));
    assert(g.storage_w == 720 && g.storage_h == 544);
    assert(finder_jpeg_geometry(720, 540, FINDER_JPEG_SAMPLE_GRAY, cap_720, &g));
}

static void check_compact(void)
{
    /* 700x540 YUV420: storage 704x544 stride 1408; pack 700 visible pixels
     * per row into tightly packed 700x540.  Padding columns/rows must not
     * appear in visible output. */
    finder_jpeg_geometry_t g;
    const size_t cap = (size_t)720 * 720 * 2;
    assert(finder_jpeg_geometry(700, 540, FINDER_JPEG_SAMPLE_420, cap, &g));
    static uint8_t buf[720u * 720u * 2u];
    memset(buf, 0xEE, sizeof(buf));
    for (uint32_t y = 0; y < g.storage_h; y++) {
        for (uint32_t x = 0; x < g.storage_w; x++) {
            uint16_t v = (uint16_t)((y * 1000u + x) & 0xFFFFu);
            memcpy(buf + (size_t)y * g.stride_bytes + (size_t)x * 2u, &v, 2u);
        }
    }
    assert(finder_jpeg_compact_rgb565(buf, &g) == g.visible_bytes);
    for (uint32_t y = 0; y < g.visible_h; y++) {
        for (uint32_t x = 0; x < g.visible_w; x++) {
            uint16_t expected = (uint16_t)((y * 1000u + x) & 0xFFFFu);
            uint16_t actual = 0;
            memcpy(&actual, buf + ((size_t)y * g.visible_w + x) * 2u, 2u);
            assert(actual == expected);
        }
    }
    /* Visible size is 700x540x2; anything at/after visible_bytes is ignored. */
    assert(g.visible_bytes == 700u * 540u * 2u);
    assert(finder_jpeg_compact_rgb565(NULL, &g) == 0);
    finder_jpeg_geometry_t bad = g;
    bad.stride_bytes = 100;
    assert(finder_jpeg_compact_rgb565(buf, &bad) == 0);
}

int main(void)
{
    check_geometry();
    check_compact();
    printf("finder_jpeg_layout: all checks passed\n");
    return 0;
}
