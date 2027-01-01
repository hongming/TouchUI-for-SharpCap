/* Host unit tests for finder_orientation: all rotation/flip combinations,
 * forward/inverse continuous mapping and RGB565 pixel permutation. */
#include "finder_orientation.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

static int failures = 0;
#define CHECK(cond) do { \
    if (!(cond)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); failures++; } \
} while (0)
#define NEAR(a, b) (fabsf((float)(a) - (float)(b)) < 1e-4f)

int main(void)
{
    const int src_w = 5, src_h = 3;
    finder_orientation_t o;
    CHECK(finder_orient_valid(NULL) == false);
    o = (finder_orientation_t){.rotation = 4u, .flip_h = false, .flip_v = false};
    CHECK(!finder_orient_valid(&o));
    o = (finder_orientation_t){.rotation = 0u, .flip_h = false, .flip_v = false};
    CHECK(finder_orient_valid(&o));
    int ow = 0, oh = 0;
    finder_orient_dims(src_w, src_h, &o, &ow, &oh);
    CHECK(ow == 5 && oh == 3);
    finder_orient_dims(0, src_h, &o, &ow, &oh);
    CHECK(ow == 0 && oh == 0);

    /* 1. Every rotation x flip combination: dims, corners, forward/inverse
     * centre and off-centre points round-trip within float tolerance. */
    for (uint8_t rot = 0; rot <= 3; rot++) {
        for (int fh = 0; fh <= 1; fh++) {
            for (int fv = 0; fv <= 1; fv++) {
                o = (finder_orientation_t){.rotation = rot,
                                           .flip_h = fh != 0,
                                           .flip_v = fv != 0};
                finder_orient_dims(src_w, src_h, &o, &ow, &oh);
                CHECK((rot & 1u) ? (ow == src_h && oh == src_w)
                                 : (ow == src_w && oh == src_h));
                float pts[5][2] = {
                    {0.0f, 0.0f}, {5.0f, 0.0f}, {0.0f, 3.0f}, {5.0f, 3.0f},
                    {1.7f, 2.2f}
                };
                for (int i = 0; i < 5; i++) {
                    float x = 0.0f, y = 0.0f, u = 0.0f, v = 0.0f;
                    CHECK(finder_orient_point(&o, 5.0f, 3.0f, pts[i][0], pts[i][1], &x, &y));
                    CHECK(x >= -1e-4f && x <= (float)ow + 1e-4f);
                    CHECK(y >= -1e-4f && y <= (float)oh + 1e-4f);
                    CHECK(finder_orient_point_inverse(&o, 5.0f, 3.0f, x, y, &u, &v));
                    CHECK(NEAR(u, pts[i][0]) && NEAR(v, pts[i][1]));
                }
            }
        }
    }

    /* 2. Explicit orientation semantics: flips first in source space, then
     * clockwise rotation. */
    o = (finder_orientation_t){.rotation = 1u, .flip_h = false, .flip_v = false};
    float x = 0.0f, y = 0.0f;
    CHECK(finder_orient_point(&o, 5.0f, 3.0f, 0.0f, 0.0f, &x, &y));
    CHECK(NEAR(x, 3.0f) && NEAR(y, 0.0f)); /* top-left -> top-right */
    o = (finder_orientation_t){.rotation = 0u, .flip_h = true, .flip_v = false};
    CHECK(finder_orient_point(&o, 5.0f, 3.0f, 1.0f, 2.0f, &x, &y));
    CHECK(NEAR(x, 4.0f) && NEAR(y, 2.0f));
    o = (finder_orientation_t){.rotation = 0u, .flip_h = false, .flip_v = true};
    CHECK(finder_orient_point(&o, 5.0f, 3.0f, 1.0f, 2.0f, &x, &y));
    CHECK(NEAR(x, 1.0f) && NEAR(y, 1.0f));
    o = (finder_orientation_t){.rotation = 1u, .flip_h = true, .flip_v = false};
    CHECK(finder_orient_point(&o, 5.0f, 3.0f, 0.0f, 0.0f, &x, &y));
    CHECK(NEAR(x, 3.0f) && NEAR(y, 5.0f)); /* flips to (5,0), then 90CW -> (3,5) */

    /* 3. RGB565 permutation for all 16 states: every source pixel maps to
     * the destination pixel containing its mapped centre, bijectively. */
    uint16_t src[5 * 3];
    uint16_t dst[5 * 3];
    for (int i = 0; i < src_w * src_h; i++) {
        src[i] = (uint16_t)(0x1000u + (uint16_t)i);
    }
    for (uint8_t rot = 0; rot <= 3; rot++) {
        for (int fh = 0; fh <= 1; fh++) {
            for (int fv = 0; fv <= 1; fv++) {
                o = (finder_orientation_t){.rotation = rot,
                                           .flip_h = fh != 0,
                                           .flip_v = fv != 0};
                memset(dst, 0, sizeof(dst));
                finder_orient_dims(src_w, src_h, &o, &ow, &oh);
                finder_orient_rgb565(src, src_w, src_h, dst, &o);
                int seen_src[15] = {0};
                int seen_dst[15] = {0};
                for (int sy = 0; sy < src_h; sy++) {
                    for (int sx = 0; sx < src_w; sx++) {
                        float xc = 0.0f, yc = 0.0f;
                        CHECK(finder_orient_point(&o, (float)src_w, (float)src_h,
                                                  (float)sx + 0.5f, (float)sy + 0.5f,
                                                  &xc, &yc));
                        int dx = (int)floorf(xc);
                        int dy = (int)floorf(yc);
                        CHECK(dx >= 0 && dx < ow && dy >= 0 && dy < oh);
                        uint16_t value = src[sy * src_w + sx];
                        CHECK(dst[dy * ow + dx] == value);
                        CHECK(seen_src[value - 0x1000u] == 0);
                        CHECK(seen_dst[dy * ow + dx] == 0);
                        seen_src[value - 0x1000u] = 1;
                        seen_dst[dy * ow + dx] = 1;
                    }
                }
            }
        }
    }
    /* 4. Invalid arguments are ignored safely. */
    finder_orient_rgb565(NULL, src_w, src_h, dst, &o);
    finder_orient_rgb565(src, 0, src_h, dst, &o);
    CHECK(!finder_orient_point(NULL, 5.0f, 3.0f, 0.0f, 0.0f, &x, &y));
    CHECK(!finder_orient_point(&o, 5.0f, 3.0f, NAN, 0.0f, &x, &y));

    if (failures == 0) {
        printf("finder_orientation: all checks passed\n");
        return 0;
    }
    printf("finder_orientation: %d failure(s)\n", failures);
    return 1;
}
