/* Host unit tests for Phase 07R angular reticle math and ring specs. */
#include "finder_reticle.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

static int failures = 0;
#define CHECK(cond) do { \
    if (!(cond)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); failures++; } \
} while (0)
#define NEAR(a, b) (fabsf((float)(a) - (float)(b)) < 0.01f)

int main(void)
{
    int count = 0;
    const finder_reticle_ring_spec_t *rings;

    /* 1. Mode -> ring diameter specs (diameters, never radii). */
    rings = finder_reticle_ring_specs(FINDER_PREFS_RETICLE_OFF, &count);
    CHECK(rings == NULL && count == 0);
    rings = finder_reticle_ring_specs(FINDER_PREFS_RETICLE_CROSSHAIR, &count);
    CHECK(rings == NULL && count == 0);
    rings = finder_reticle_ring_specs(FINDER_PREFS_RETICLE_TELRAD, &count);
    CHECK(rings != NULL && count == 3);
    CHECK(NEAR(rings[0].diameter_deg, 0.5f) && NEAR(rings[0].radius_deg, 0.25f) &&
          NEAR(rings[0].radius_arcmin, 15.0f));
    CHECK(NEAR(rings[1].diameter_deg, 2.0f) && NEAR(rings[1].radius_deg, 1.0f) &&
          NEAR(rings[1].radius_arcmin, 60.0f));
    CHECK(NEAR(rings[2].diameter_deg, 4.0f) && NEAR(rings[2].radius_deg, 2.0f) &&
          NEAR(rings[2].radius_arcmin, 120.0f));
    rings = finder_reticle_ring_specs(FINDER_PREFS_RETICLE_PRECISION, &count);
    CHECK(rings != NULL && count == 3);
    CHECK(NEAR(rings[0].diameter_deg, 0.25f) && NEAR(rings[0].radius_deg, 0.125f) &&
          NEAR(rings[0].radius_arcmin, 7.5f));
    CHECK(NEAR(rings[1].diameter_deg, 0.5f) && NEAR(rings[1].radius_deg, 0.25f));
    CHECK(NEAR(rings[2].diameter_deg, 1.0f) && NEAR(rings[2].radius_deg, 0.5f) &&
          NEAR(rings[2].radius_arcmin, 30.0f));
    CHECK(strstr(rings[0].label, "0.25") != NULL);

    /* 2. Explicit spec example: 10 arcsec/pixel -> radius in pixels. */
    CHECK(NEAR(finder_reticle_radius_px(0.25f, 10.0f), 45.0f));
    CHECK(NEAR(finder_reticle_radius_px(0.5f, 10.0f), 90.0f));
    CHECK(NEAR(finder_reticle_radius_px(1.0f, 10.0f), 180.0f));
    CHECK(NEAR(finder_reticle_radius_px(2.0f, 10.0f), 360.0f));
    CHECK(NEAR(finder_reticle_radius_px(4.0f, 10.0f), 720.0f));
    /* Diameter/radius are not confused. */
    CHECK(!NEAR(finder_reticle_radius_px(1.0f, 10.0f), 360.0f));
    CHECK(NEAR(finder_reticle_radius_px(1.0f, 20.0f), 90.0f));
    CHECK(finder_reticle_radius_px(0.0f, 10.0f) == 0.0f);
    CHECK(finder_reticle_radius_px(-1.0f, 10.0f) == 0.0f);
    CHECK(finder_reticle_radius_px(1.0f, 0.0f) == 0.0f);
    CHECK(finder_reticle_radius_px(1.0f, -2.0f) == 0.0f);
    CHECK(finder_reticle_radius_px(NAN, 10.0f) == 0.0f);
    CHECK(finder_reticle_radius_px(1.0f, INFINITY) == 0.0f);

    /* Adaptive ring sampling stays smooth while reducing draw segments. */
    CHECK(finder_reticle_sample_count(0.0f) == 0);
    CHECK(finder_reticle_sample_count(-1.0f) == 0);
    CHECK(finder_reticle_sample_count(NAN) == 0);
    CHECK(finder_reticle_sample_count(INFINITY) == 0);
    CHECK(finder_reticle_sample_count(45.0f) == 48);
    CHECK(finder_reticle_sample_count(180.0f) == 64);
    CHECK(finder_reticle_sample_count(360.0f) == 64);
    CHECK(finder_reticle_sample_count(720.0f) == 96);
    CHECK(finder_reticle_sample_count(10000.0f) == 96);
    /* Chord sagitta of a 360 px radius ring at 64 samples is < 0.5 px. */
    CHECK(360.0f * (1.0f - cosf(3.14159265f / 64.0f)) < 0.5f);

    /* 3. Sampled circle stays on radius and closes. */
    float xs[128], ys[128];
    int n = finder_reticle_circle_points(640.0f, 480.0f, 180.0f, 128, xs, ys, 128);
    CHECK(n == 128);
    for (int i = 0; i < n; i++) {
        float dx = xs[i] - 640.0f, dy = ys[i] - 480.0f;
        CHECK(NEAR(sqrtf(dx * dx + dy * dy), 180.0f));
    }
    CHECK(NEAR(xs[0], 820.0f) && NEAR(ys[0], 480.0f));
    CHECK(NEAR(xs[32], 640.0f) && NEAR(ys[32], 660.0f));
    CHECK(finder_reticle_circle_points(640, 480, 180, 2, xs, ys, 128) == 0);
    CHECK(finder_reticle_circle_points(640, 480, 180, 128, xs, ys, 64) == 0);
    CHECK(finder_reticle_circle_points(640, 480, 0, 128, xs, ys, 128) == 0);
    CHECK(finder_reticle_circle_points(640, 480, 180, 128, NULL, ys, 128) == 0);

    /* 4. Diameter labels: inside visible image + viewport only, never in
     * black bars/status/dock; overlap hides lower-priority outer labels. */
    int lx = 0, ly = 0;
    /* Anchor well inside a 720x540 viewport; label fits. */
    CHECK(finder_reticle_label_box(300, 200, 42, 20, 0, 0, 720, 540, 720, 540,
                                   &lx, &ly));
    CHECK(lx == 304 && ly == 178);
    /* Letterboxed image rect [0,720]x[90,630]: anchor near top bar fails. */
    CHECK(!finder_reticle_label_box(300, 95, 42, 20, 0, 90, 720, 630, 720, 720,
                                    &lx, &ly));
    CHECK(finder_reticle_label_box(300, 200, 42, 20, 0, 90, 720, 630, 720, 720,
                                   &lx, &ly));
    /* Right/bottom edge clipping fails; anchor too low fails. */
    CHECK(!finder_reticle_label_box(700, 200, 42, 20, 0, 0, 720, 540, 720, 540,
                                    &lx, &ly));
    CHECK(!finder_reticle_label_box(300, 560, 42, 20, 0, 0, 720, 540, 720, 540,
                                    &lx, &ly));
    CHECK(!finder_reticle_label_box(300, 200, 0, 20, 0, 0, 720, 540, 720, 540,
                                    &lx, &ly));
    /* Overlap detection: touching edges do not overlap; inside does. */
    CHECK(!finder_reticle_rects_overlap(10, 10, 40, 20, 50, 10, 40, 20));
    CHECK(!finder_reticle_rects_overlap(10, 10, 40, 20, 10, 30, 40, 20));
    CHECK(finder_reticle_rects_overlap(10, 10, 40, 20, 49, 29, 40, 20));
    CHECK(finder_reticle_rects_overlap(10, 10, 40, 20, 10, 10, 40, 20));
    CHECK(!finder_reticle_rects_overlap(10, 10, 0, 20, 10, 10, 40, 20));

    if (failures == 0) {
        printf("finder_reticle: all checks passed\n");
        return 0;
    }
    printf("finder_reticle: %d failure(s)\n", failures);
    return 1;
}
