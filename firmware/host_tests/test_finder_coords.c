/* Host unit tests for unified camera-frame -> preview -> screen transforms. */
#include "finder_coords.h"

#include <math.h>
#include <stdio.h>

static int failures = 0;
#define CHECK(cond) do { \
    if (!(cond)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); failures++; } \
} while (0)
#define NEAR(a, b) (fabsf((float)(a) - (float)(b)) < 0.01f)

static finder_view_t base_view(float frame_w, float frame_h, float img_w, float img_h,
                               float view_w, float view_h)
{
    finder_view_t v = {0};
    v.frame_w = frame_w; v.frame_h = frame_h;
    v.img_w = img_w; v.img_h = img_h;
    v.view_x = 0.0f; v.view_y = 52.0f;
    v.view_w = view_w; v.view_h = view_h;
    v.zoom = 1.0f;
    return v;
}

int main(void)
{
    finder_view_t v;
    finder_transform_t tr;
    float x, y, fx, fy, ix, iy, sx, sy;

    /* 1. 4:3 full-frame image in a 4:3 viewport (720x540 at y=52): centre and
     * all four frame corners map exactly onto the viewport. */
    v = base_view(1280.0f, 960.0f, 960.0f, 720.0f, 720.0f, 540.0f);
    finder_coords_compute(&v, &tr);
    CHECK(tr.valid);
    CHECK(NEAR(tr.fit_scale, 0.75f));
    CHECK(NEAR(tr.scale, 0.75f));
    CHECK(finder_coords_frame_to_screen(&v, &tr, 640.0f, 480.0f, &sx, &sy));
    CHECK(NEAR(sx, 360.0f) && NEAR(sy, 322.0f)); /* 52 + 270 */
    float pts[4][2] = {{0.0f, 0.0f}, {1280.0f, 0.0f}, {0.0f, 960.0f}, {1280.0f, 960.0f}};
    float expect[4][2] = {{0.0f, 52.0f}, {720.0f, 52.0f}, {0.0f, 592.0f}, {720.0f, 592.0f}};
    for (int i = 0; i < 4; i++) {
        CHECK(finder_coords_frame_to_screen(&v, &tr, pts[i][0], pts[i][1], &sx, &sy));
        CHECK(NEAR(sx, expect[i][0]) && NEAR(sy, expect[i][1]));
        CHECK(finder_coords_screen_to_frame(&v, &tr, sx, sy, &fx, &fy));
        CHECK(NEAR(fx, pts[i][0]) && NEAR(fy, pts[i][1]));
    }

    /* 2. Non-square 16:9 image in a 4:3 viewport: contain fit + black bars
     * top/bottom; stage 2 (1280x720 camera frame) -> JPEG 640x360 (0.5). */
    v = base_view(1280.0f, 720.0f, 640.0f, 360.0f, 720.0f, 540.0f);
    finder_coords_compute(&v, &tr);
    CHECK(tr.valid);
    CHECK(NEAR(tr.fit_scale, 1.125f)); /* 720/640, 540/360=1.5 -> min */
    CHECK(NEAR(tr.img_left, 0.0f));
    CHECK(NEAR(tr.img_top, 52.0f + 67.5f));
    CHECK(finder_coords_frame_to_image(&v, 640.0f, 360.0f, &ix, &iy));
    CHECK(NEAR(ix, 320.0f) && NEAR(iy, 180.0f));
    CHECK(finder_coords_frame_to_screen(&v, &tr, 1280.0f, 0.0f, &sx, &sy));
    CHECK(NEAR(sx, 720.0f) && NEAR(sy, 52.0f + 67.5f));
    CHECK(finder_coords_frame_to_screen(&v, &tr, 1280.0f, 720.0f, &sx, &sy));
    CHECK(NEAR(sx, 720.0f) && NEAR(sy, 592.0f - 67.5f));
    CHECK(finder_coords_screen_to_frame(&v, &tr, sx, sy, &fx, &fy));
    CHECK(NEAR(fx, 1280.0f) && NEAR(fy, 720.0f));
    /* Pillarboxed 3:4 image in 4:3 viewport: bars left/right. */
    v = base_view(600.0f, 800.0f, 300.0f, 400.0f, 720.0f, 540.0f);
    finder_coords_compute(&v, &tr);
    CHECK(NEAR(tr.fit_scale, 1.35f)); /* 540/400, 720/300=2.4 */
    CHECK(NEAR(tr.img_left, 360.0f - 300.0f * 1.35f * 0.5f));
    CHECK(NEAR(tr.img_top, 52.0f));

    /* 3. Zoom and pan round-trips across zoom levels and pan limits. */
    v = base_view(1280.0f, 960.0f, 960.0f, 720.0f, 720.0f, 540.0f);
    finder_coords_compute(&v, &tr);
    CHECK(finder_coords_frame_to_screen(&v, &tr, 640.0f, 480.0f, &sx, &sy));
    CHECK(NEAR(sx, 360.0f) && NEAR(sy, 322.0f));
    float zooms[3] = {1.0f, 2.0f, 4.0f};
    for (int z = 0; z < 3; z++) {
        v.zoom = zooms[z];
        v.pan_x = 0.0f; v.pan_y = 0.0f;
        finder_coords_compute(&v, &tr);
        CHECK(NEAR(tr.scale, 0.75f * zooms[z]));
        CHECK(finder_coords_frame_to_screen(&v, &tr, 640.0f, 480.0f, &sx, &sy));
        CHECK(NEAR(sx, 360.0f) && NEAR(sy, 322.0f)); /* centre stays centre */
        /* Edge point and arbitrary point round-trip. */
        CHECK(finder_coords_frame_to_screen(&v, &tr, 0.0f, 0.0f, &sx, &sy));
        CHECK(finder_coords_screen_to_frame(&v, &tr, sx, sy, &fx, &fy));
        CHECK(NEAR(fx, 0.0f) && NEAR(fy, 0.0f));
        CHECK(finder_coords_frame_to_screen(&v, &tr, 333.3f, 777.7f, &sx, &sy));
        CHECK(finder_coords_screen_to_frame(&v, &tr, sx, sy, &fx, &fy));
        CHECK(NEAR(fx, 333.3f) && NEAR(fy, 777.7f));
    }
    /* Extreme pan is clamped at each zoom: image edge stops at viewport edge. */
    for (int z = 0; z < 3; z++) {
        v.zoom = zooms[z];
        v.pan_x = 100000.0f; v.pan_y = -100000.0f;
        finder_coords_clamp_pan(&v, &v.pan_x, &v.pan_y);
        finder_coords_compute(&v, &tr);
        if (z == 0) {
            CHECK(NEAR(v.pan_x, 0.0f) && NEAR(v.pan_y, 0.0f));
        } else {
            float half_w = 960.0f * tr.scale * 0.5f;
            float half_h = 720.0f * tr.scale * 0.5f;
            CHECK(NEAR(v.pan_x, half_w - 360.0f));
            CHECK(NEAR(v.pan_y, -(half_h - 270.0f)));
            /* Left edge of image is at viewport left limit, bottom at bottom. */
            float left_edge = tr.img_left;
            float bottom_edge = tr.img_top + 720.0f * tr.scale;
            CHECK(NEAR(left_edge, 0.0f));
            CHECK(NEAR(bottom_edge, 592.0f));
        }
    }
    /* Negative extreme pan symmetric. */
    v.zoom = 2.0f; v.pan_x = -100000.0f; v.pan_y = 100000.0f;
    finder_coords_clamp_pan(&v, &v.pan_x, &v.pan_y);
    finder_coords_compute(&v, &tr);
    CHECK(NEAR(tr.img_left + 960.0f * tr.scale, 720.0f));
    CHECK(NEAR(tr.img_top, 52.0f));

    /* 4. Raw camera pixel -> ROI/Binning frame pixel -> JPEG -> screen. */
    finder_camera_geometry_t geom = {.sensor_w = 3840, .sensor_h = 2160,
                                     .roi_x = 100.0f, .roi_y = 50.0f,
                                     .roi_w = 1920.0f, .roi_h = 1080.0f,
                                     .binning = 2.0f};
    CHECK(finder_coords_raw_to_frame(&geom, 300.0f, 250.0f, &fx, &fy));
    CHECK(NEAR(fx, 100.0f) && NEAR(fy, 100.0f));
    CHECK(finder_coords_frame_to_raw(&geom, 100.0f, 100.0f, &x, &y));
    CHECK(NEAR(x, 300.0f) && NEAR(y, 250.0f));
    CHECK(!finder_coords_raw_to_frame(NULL, 0, 0, &fx, &fy));
    geom.binning = 0.0f;
    CHECK(!finder_coords_raw_to_frame(&geom, 0, 0, &fx, &fy));
    geom.binning = 2.0f;
    CHECK(finder_coords_raw_to_frame(&geom, 100.0f, 50.0f, &fx, &fy));
    CHECK(NEAR(fx, 0.0f) && NEAR(fy, 0.0f));

    /* 5. Optical axis seam: default centre; custom calibrated axis follows
     * image coordinates under zoom/pan (Phase 06 replacement interface). */
    v = base_view(1280.0f, 960.0f, 960.0f, 720.0f, 720.0f, 540.0f);
    finder_coords_optical_axis(&v, &fx, &fy);
    CHECK(NEAR(fx, 640.0f) && NEAR(fy, 480.0f));
    v.optical_axis_set = true;
    v.optical_axis_x = 740.0f; /* +100 frame px right of centre */
    v.optical_axis_y = 480.0f;
    finder_coords_optical_axis(&v, &fx, &fy);
    CHECK(NEAR(fx, 740.0f) && NEAR(fy, 480.0f));
    v.zoom = 1.0f; v.pan_x = 0.0f; v.pan_y = 0.0f;
    finder_coords_compute(&v, &tr);
    CHECK(finder_coords_frame_to_screen(&v, &tr, fx, fy, &sx, &sy));
    float sx1 = sx;
    /* 100 frame px * (JPEG 0.75) * (view fit 0.75) */
    CHECK(NEAR(sx1 - 360.0f, 100.0f * 0.75f * 0.75f));
    v.zoom = 2.0f; v.pan_x = 0.0f; v.pan_y = 0.0f;
    finder_coords_compute(&v, &tr);
    CHECK(finder_coords_frame_to_screen(&v, &tr, fx, fy, &sx, &sy));
    CHECK(NEAR(sx - 360.0f, 2.0f * (sx1 - 360.0f))); /* zoom moves off-centre axis */
    v.pan_x = 20.0f; v.pan_y = -10.0f;
    finder_coords_compute(&v, &tr);
    CHECK(finder_coords_frame_to_screen(&v, &tr, fx, fy, &sx, &sy));
    CHECK(NEAR(sx, 360.0f + 2.0f * (sx1 - 360.0f) + 20.0f));
    CHECK(NEAR(sy, 322.0f - 10.0f));

    /* 6. Invalid inputs fail cleanly instead of producing NaN/inf. */
    finder_view_t bad = base_view(0.0f, 0.0f, 0.0f, 0.0f, 720.0f, 540.0f);
    finder_coords_compute(&bad, &tr);
    CHECK(!tr.valid);
    CHECK(!finder_coords_frame_to_screen(&bad, &tr, 0, 0, &sx, &sy));
    CHECK(!finder_coords_screen_to_frame(&bad, &tr, 0, 0, &fx, &fy));
    CHECK(!finder_coords_frame_to_screen(NULL, &tr, 0, 0, &sx, &sy));
    finder_coords_optical_axis(NULL, &fx, &fy);
    CHECK(NEAR(fx, 0.0f) && NEAR(fy, 0.0f));

    if (failures == 0) {
        printf("finder_coords: all checks passed\n");
        return 0;
    }
    printf("finder_coords: %d failure(s)\n", failures);
    return 1;
}
