#include "finder_image_transform.h"
#include "finder_orientation.h"
#include "finder_red_preview.h"

#include <stdio.h>
#include <string.h>

static int failures = 0;
#define CHECK(cond) do { \
    if (!(cond)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); failures++; } \
} while (0)

static uint16_t pixel_at(int x, int y)
{
    return (uint16_t)(((x * 37 + y * 17 + 5) & 0x1Fu) << 11 |
                      ((x * 11 + y * 29 + 7) & 0x3Fu) << 5 |
                      ((x * 13 + y * 7 + 3) & 0x1Fu));
}

int main(void)
{
    /* 5x3 non-square source catches rotation/flip stride mistakes. */
    enum { W = 5, H = 3, MAXPIX = W * H };
    uint16_t src[MAXPIX], expected[MAXPIX], actual[MAXPIX];
    for (int y = 0; y < H; y++) {
        for (int x = 0; x < W; x++) {
            src[y * W + x] = pixel_at(x, y);
        }
    }
    uint8_t gains[] = {0, 10, 60, 100};
    for (uint8_t rotation = 0; rotation <= 3; rotation++) {
        for (int flips = 0; flips < 4; flips++) {
            finder_orientation_t orient;
            orient.rotation = rotation;
            orient.flip_h = (flips & 1) != 0;
            orient.flip_v = (flips & 2) != 0;
            int out_w = 0, out_h = 0;
            finder_orient_dims(W, H, &orient, &out_w, &out_h);
            CHECK(out_w * out_h == W * H);
            for (size_t gi = 0; gi < sizeof(gains) / sizeof(gains[0]); gi++) {
                uint8_t gain = gains[gi];
                /* Old two-pass reference: red in place then orient transform. */
                memcpy(expected, src, sizeof(src));
                if (gain > 0) {
                    finder_red_convert_rgb565(expected, MAXPIX, gain);
                }
                uint16_t oriented[MAXPIX];
                finder_orient_rgb565(expected, W, H, oriented, &orient);
                memset(actual, 0xA5, sizeof(actual));
                finder_transform_rgb565(src, W, H, actual, &orient, gain);
                CHECK(memcmp(actual, oriented, sizeof(oriented)) == 0);
                /* Source must remain untouched by the combined traversal. */
                for (int i = 0; i < MAXPIX; i++) {
                    CHECK(src[i] == pixel_at(i % W, i / W));
                }
            }
        }
    }
    finder_orientation_t ident = {0, false, false};
    CHECK(finder_image_transform_identity(&ident));
    finder_orientation_t rot = {1, false, false};
    CHECK(!finder_image_transform_identity(&rot));
    finder_orientation_t flip = {0, true, false};
    CHECK(!finder_image_transform_identity(&flip));
    /* Invalid dimensions are ignored safely. */
    finder_transform_rgb565(src, 0, H, actual, &ident, 0);
    finder_transform_rgb565(NULL, W, H, actual, &ident, 0);
    finder_transform_rgb565(src, W, H, NULL, &ident, 0);

    if (failures == 0) {
        printf("finder_image_transform: all checks passed\n");
        return 0;
    }
    printf("finder_image_transform: %d failure(s)\n", failures);
    return 1;
}
