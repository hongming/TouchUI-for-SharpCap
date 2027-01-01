/* Host unit tests for finder_red_convert_rgb565. */
#include "finder_red_preview.h"

#include <stdio.h>

static int failures = 0;

#define CHECK(cond) do { \
    if (!(cond)) { \
        fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
        failures++; \
    } \
} while (0)

int main(void)
{
    /* Grey ramp: red channel only, G/B zero, monotonic brightness. */
    uint16_t px[64];
    for (int i = 0; i < 64; i++) {
        uint16_t r5 = (uint16_t)(i / 2);
        uint16_t g6 = (uint16_t)i;
        uint16_t b5 = (uint16_t)(i / 2);
        px[i] = (uint16_t)((r5 << 11) | (g6 << 5) | b5); /* grey ramp */
    }
    finder_red_convert_rgb565(px, 64, 100);
    uint16_t prev = 0;
    for (int i = 0; i < 64; i++) {
        CHECK((px[i] & 0x07FF) == 0); /* green + blue zero */
        CHECK(px[i] >= prev);         /* monotonic */
        prev = px[i];
    }
    CHECK(px[0] == 0);
    CHECK(px[63] == (uint16_t)(31u << 11));

    /* Pure colours map to weighted luminance. */
    CHECK(finder_red_luminance_rgb565((uint16_t)(31u << 11)) == 76);
    CHECK(finder_red_luminance_rgb565((uint16_t)(63u << 5)) == 149);
    CHECK(finder_red_luminance_rgb565(31u) == 29);
    CHECK(finder_red_luminance_rgb565(0) == 0);

    /* White maps to max red; red-only input stays red. */
    uint16_t white = 0xFFFFu;
    finder_red_convert_rgb565(&white, 1, 100);
    CHECK(white == (uint16_t)(31u << 11));
    uint16_t red = (uint16_t)(31u << 11);
    finder_red_convert_rgb565(&red, 1, 100);
    CHECK(red == (uint16_t)((76u >> 3) << 11));

    /* Deep-night gain lowers brightness but keeps ordering. */
    uint16_t dim[4] = {0x18E3u, 0x52AAu, 0x8C71u, 0xFFFFu}; /* 4 grey levels */
    uint16_t full[4];
    for (int i = 0; i < 4; i++) full[i] = dim[i];
    finder_red_convert_rgb565(full, 4, 100);
    finder_red_convert_rgb565(dim, 4, 70);
    for (int i = 0; i < 4; i++) {
        CHECK((dim[i] & 0x07FF) == 0);
        CHECK(dim[i] <= full[i]);
        if (i > 0) CHECK(dim[i] >= dim[i - 1]);
    }
    CHECK(dim[0] < full[0] || full[0] == 0);

    /* NULL / zero count are safe. */
    finder_red_convert_rgb565(NULL, 10, 100);
    uint16_t keep = 0x1234u;
    finder_red_convert_rgb565(&keep, 0, 100);
    CHECK(keep == 0x1234u);

    if (failures == 0) {
        printf("finder_red_preview: all checks passed\n");
        return 0;
    }
    printf("finder_red_preview: %d failure(s)\n", failures);
    return 1;
}
