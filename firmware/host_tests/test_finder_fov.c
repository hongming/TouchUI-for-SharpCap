/* Host unit tests for finder_fov clipping, view orientation and N/E arrows. */
#include "finder_fov.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

static int failures = 0;
#define CHECK(cond) do { \
    if (!(cond)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); failures++; } \
} while (0)
#define NEAR(a, b) (fabsf((float)(a) - (float)(b)) < 0.01f)

static finder_view_t make_view(uint8_t rot, bool fh, bool fv, int src_w, int src_h,
                               float zoom, float pan_x, float pan_y)
{
    finder_view_t v = {0};
    v.frame_w = 1280.0f; v.frame_h = 960.0f;
    finder_orientation_t o = {.rotation = rot, .flip_h = fh, .flip_v = fv};
    int ow = 0, oh = 0;
    finder_orient_dims(src_w, src_h, &o, &ow, &oh);
    v.img_w = (float)ow; v.img_h = (float)oh;
    v.view_x = 0.0f; v.view_y = 52.0f;
    v.view_w = 720.0f; v.view_h = 540.0f;
    v.zoom = zoom; v.pan_x = pan_x; v.pan_y = pan_y;
    v.orientation_rotation = rot;
    v.orientation_flip_h = fh;
    v.orientation_flip_v = fv;
    return v;
}

int main(void)
{
    float cxf[64], cyf[64];
    finder_fov_segment_t out[128];
    bool visible = false, exceeds = false;

    /* 1. Fully visible circle: all polygon edges retained inside the image
     * rectangle, no frame-exceed flag, coordinates match finder_coords. */
    finder_view_t v = make_view(0, false, false, 960, 720, 1.0f, 0.0f, 0.0f);
    finder_transform_t tr;
    finder_coords_compute(&v, &tr);
    int n = 64;
    for (int i = 0; i < n; i++) {
        float a = 6.28318530718f * (float)i / (float)n;
        cxf[i] = 640.0f + 200.0f * cosf(a);
        cyf[i] = 480.0f + 200.0f * sinf(a);
    }
    int segs = finder_fov_polyline_to_screen(&v, &tr, cxf, cyf, n, out, 128,
                                             &visible, &exceeds);
    CHECK(segs == n);
    CHECK(visible && !exceeds);
    for (int i = 0; i < segs; i++) {
        CHECK(out[i].x1 >= -0.02f && out[i].x1 <= 720.02f);
        CHECK(out[i].y1 >= -0.02f && out[i].y1 <= 540.02f);
        CHECK(out[i].x2 >= -0.02f && out[i].x2 <= 720.02f);
        CHECK(out[i].y2 >= -0.02f && out[i].y2 <= 540.02f);
    }
    float sx = 0.0f, sy = 0.0f;
    CHECK(finder_coords_frame_to_screen(&v, &tr, cxf[0], cyf[0], &sx, &sy));
    CHECK(NEAR(out[0].x1, sx - v.view_x) && NEAR(out[0].y1, sy - v.view_y));
    CHECK(NEAR(out[63].x2, sx - v.view_x) && NEAR(out[63].y2, sy - v.view_y));

    /* 2. Circle extending beyond frame + viewport: clipped arcs stay inside
     * the visible image rect, exceeds_frame is true. */
    for (int i = 0; i < n; i++) {
        float a = 6.28318530718f * (float)i / (float)n;
        cxf[i] = 1200.0f + 350.0f * cosf(a);
        cyf[i] = 480.0f + 350.0f * sinf(a);
    }
    segs = finder_fov_polyline_to_screen(&v, &tr, cxf, cyf, n, out, 128,
                                         &visible, &exceeds);
    CHECK(exceeds);
    CHECK(visible);
    CHECK(segs > 0 && segs < n);
    for (int i = 0; i < segs; i++) {
        CHECK(out[i].x1 >= -0.02f && out[i].x1 <= 720.02f);
        CHECK(out[i].y1 >= -0.02f && out[i].y1 <= 540.02f);
        CHECK(out[i].x2 >= -0.02f && out[i].x2 <= 720.02f);
        CHECK(out[i].y2 >= -0.02f && out[i].y2 <= 540.02f);
    }

    /* 3. Circle entirely outside frame: no visible segments, exceeded. */
    for (int i = 0; i < n; i++) {
        float a = 6.28318530718f * (float)i / (float)n;
        cxf[i] = -500.0f + 100.0f * cosf(a);
        cyf[i] = 480.0f + 100.0f * sinf(a);
    }
    segs = finder_fov_polyline_to_screen(&v, &tr, cxf, cyf, n, out, 128,
                                         &visible, &exceeds);
    CHECK(segs == 0 && !visible && exceeds);

    /* 4. Every rotation/flip combination: optical-axis frame point and FOV
     * sample map through the same transform; zoom/pan changes only screen
     * coordinates, never frame geometry. */
    for (uint8_t rot = 0; rot <= 3; rot++) {
        for (int fh = 0; fh <= 1; fh++) {
            for (int fv = 0; fv <= 1; fv++) {
                v = make_view(rot, fh != 0, fv != 0, 960, 720, 1.0f, 0.0f, 0.0f);
                v.optical_axis_set = true;
                v.optical_axis_x = 700.0f;
                v.optical_axis_y = 420.0f;
                finder_coords_compute(&v, &tr);
                CHECK(tr.valid);
                CHECK(finder_coords_frame_to_screen(&v, &tr, 700.0f, 420.0f, &sx, &sy));
                float fx = 0.0f, fy = 0.0f;
                CHECK(finder_coords_screen_to_frame(&v, &tr, sx, sy, &fx, &fy));
                CHECK(NEAR(fx, 700.0f) && NEAR(fy, 420.0f));
                /* Frame viewport corners map back exactly for every state. */
                float corners[4][2] = {{0, 0}, {1280, 0}, {0, 960}, {1280, 960}};
                for (int i = 0; i < 4; i++) {
                    CHECK(finder_coords_frame_to_screen(&v, &tr, corners[i][0], corners[i][1], &sx, &sy));
                    CHECK(sx >= -0.02f && sx <= 720.02f && sy >= 52.0f - 0.02f && sy <= 592.0f + 0.02f);
                    CHECK(finder_coords_screen_to_frame(&v, &tr, sx, sy, &fx, &fy));
                    CHECK(NEAR(fx, corners[i][0]) && NEAR(fy, corners[i][1]));
                }
                /* A small polygon stays visible and clipped under zoom/pan. */
                v.zoom = 2.0f; v.pan_x = 30.0f; v.pan_y = -20.0f;
                finder_coords_compute(&v, &tr);
                for (int i = 0; i < 16; i++) {
                    float a = 6.28318530718f * (float)i / 16.0f;
                    cxf[i] = 700.0f + 20.0f * cosf(a);
                    cyf[i] = 420.0f + 20.0f * sinf(a);
                }
                segs = finder_fov_polyline_to_screen(&v, &tr, cxf, cyf, 16, out, 128,
                                                     &visible, &exceeds);
                CHECK(segs == 16 && visible && !exceeds);
            }
        }
    }

    /* 5. N/E arrow follows orientation: arrow screen direction equals the
     * mapped direction of the frame-space unit vector, for all 16 states. */
    for (uint8_t rot = 0; rot <= 3; rot++) {
        for (int fh = 0; fh <= 1; fh++) {
            for (int fv = 0; fv <= 1; fv++) {
                v = make_view(rot, fh != 0, fv != 0, 960, 720, 1.0f, 0.0f, 0.0f);
                finder_coords_compute(&v, &tr);
                bool tip_visible = false;
                float tip_x = 0.0f, tip_y = 0.0f;
                int count = finder_fov_arrow_segments(&v, &tr, 640.0f, 480.0f,
                                                      0.0f, -1.0f, out, 3,
                                                      &tip_visible, &tip_x, &tip_y);
                CHECK(count == 3 && tip_visible);
                float csx = 0.0f, csy = 0.0f;
                CHECK(finder_coords_frame_to_screen(&v, &tr, 640.0f, 480.0f, &csx, &csy));
                float ex = 640.0f + 0.0f, ey = 480.0f - 1.0f; /* unit frame vector */
                CHECK(finder_coords_frame_to_screen(&v, &tr, ex, ey, &ex, &ey));
                float vx = ex - csx, vy = ey - csy;
                float vlen = sqrtf(vx * vx + vy * vy);
                float ax = out[0].x2 - out[0].x1;
                float ay = out[0].y2 - out[0].y1;
                float alen = sqrtf(ax * ax + ay * ay);
                CHECK(alen > 1.0f);
                CHECK(NEAR(ax / alen, vx / vlen));
                CHECK(NEAR(ay / alen, vy / vlen));
                CHECK(NEAR(tip_x, out[0].x2) && NEAR(tip_y, out[0].y2));
            }
        }
    }

    /* 5b. Portrait frame/aspect ratio with a rotated/fixed source buffer:
     * boundary clipping and mapping stay consistent with finder_coords. */
    finder_view_t pv;
    memset(&pv, 0, sizeof(pv));
    pv.frame_w = 600.0f; pv.frame_h = 1200.0f;
    pv.img_w = 800.0f; pv.img_h = 400.0f; /* source 400x800 rotated 90 CW */
    pv.view_x = 0.0f; pv.view_y = 52.0f; pv.view_w = 720.0f; pv.view_h = 540.0f;
    pv.zoom = 1.5f;
    pv.orientation_rotation = 1u;
    pv.orientation_flip_h = true;
    pv.optical_axis_set = true;
    pv.optical_axis_x = 300.0f;
    pv.optical_axis_y = 600.0f;
    finder_coords_compute(&pv, &tr);
    CHECK(tr.valid);
    for (int i = 0; i < 64; i++) {
        float a = 6.28318530718f * (float)i / 64.0f;
        cxf[i] = 300.0f + 150.0f * cosf(a);
        cyf[i] = 600.0f + 150.0f * sinf(a);
    }
    segs = finder_fov_polyline_to_screen(&pv, &tr, cxf, cyf, 64, out, 128,
                                         &visible, &exceeds);
    CHECK(visible && !exceeds);
    CHECK(segs > 0 && segs <= 64);
    for (int i = 0; i < segs; i++) {
        CHECK(out[i].x1 >= -0.02f && out[i].x1 <= 720.02f);
        CHECK(out[i].y1 >= -0.02f && out[i].y1 <= 540.02f);
        CHECK(out[i].x2 >= -0.02f && out[i].x2 <= 720.02f);
        CHECK(out[i].y2 >= -0.02f && out[i].y2 <= 540.02f);
    }
    /* Arrow hidden when centre is outside the viewport. */
    v = make_view(0, false, false, 960, 720, 1.0f, 0.0f, 0.0f);
    finder_coords_compute(&v, &tr);
    bool tip_visible = false;
    int count = finder_fov_arrow_segments(&v, &tr, -100.0f, 480.0f,
                                          0.0f, -1.0f, out, 3,
                                          &tip_visible, NULL, NULL);
    CHECK(count == 0 && !tip_visible);

    if (failures == 0) {
        printf("finder_fov: all checks passed\n");
        return 0;
    }
    printf("finder_fov: %d failure(s)\n", failures);
    return 1;
}
