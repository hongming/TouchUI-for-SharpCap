/* Host tests for Phase 07R angular reticle placement through the unified
 * orientation + view + coordinate + clipping pipeline. */
#include "finder_reticle.h"
#include "finder_coords.h"
#include "finder_fov.h"
#include "finder_orientation.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

static int failures = 0;
#define CHECK(cond) do { \
    if (!(cond)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); failures++; } \
} while (0)
#define NEAR(a, b) (fabsf((float)(a) - (float)(b)) < 0.05f)

static finder_view_t make_view(uint8_t rot, bool fh, bool fv,
                               int frame_w, int frame_h,
                               int img_w, int img_h,
                               float view_w, float view_h,
                               float zoom, float pan_x, float pan_y)
{
    finder_view_t v;
    memset(&v, 0, sizeof(v));
    v.frame_w = (float)frame_w;
    v.frame_h = (float)frame_h;
    finder_orientation_t o = {.rotation = rot, .flip_h = fh, .flip_v = fv};
    int ow = 0, oh = 0;
    finder_orient_dims(img_w, img_h, &o, &ow, &oh);
    v.img_w = (float)ow;
    v.img_h = (float)oh;
    v.view_x = 0.0f;
    v.view_y = 52.0f;
    v.view_w = view_w;
    v.view_h = view_h;
    v.zoom = zoom;
    v.pan_x = pan_x;
    v.pan_y = pan_y;
    v.orientation_rotation = rot;
    v.orientation_flip_h = fh;
    v.orientation_flip_v = fv;
    return v;
}

int main(void)
{
    float fx[128], fy[128];
    finder_fov_segment_t segs[384];
    bool visible = false, exceeds = false;

    /* 1. 10 arcsec/px, 4:3 frame/image in a 720x540 viewport: fit=0.75.
     * Ring pixel radii are true-sky driven (45/90/180/360/720 px), and
     * screen radii follow zoom exactly: r_screen = r_px * fit * zoom. */
    const float diameters[5] = {0.25f, 0.5f, 1.0f, 2.0f, 4.0f};
    const float radii_px[5] = {45.0f, 90.0f, 180.0f, 360.0f, 720.0f};
    const float zooms[3] = {1.0f, 2.0f, 4.0f};
    for (int z = 0; z < 3; z++) {
        finder_view_t v = make_view(0, false, false, 1280, 960, 960, 720,
                                    720.0f, 540.0f, zooms[z], 0.0f, 0.0f);
        v.optical_axis_set = true;
        v.optical_axis_x = 640.0f;
        v.optical_axis_y = 480.0f;
        finder_transform_t tr;
        finder_coords_compute(&v, &tr);
        float ax = 0.0f, ay = 0.0f;
        finder_coords_optical_axis(&v, &ax, &ay);
        float asx = 0.0f, asy = 0.0f;
        CHECK(finder_coords_frame_to_screen(&v, &tr, ax, ay, &asx, &asy));
        /* Uniform frame -> screen scale: 960/1280 image scale * fit 0.75. */
        float unit = 0.75f * tr.scale;
        for (int r = 0; r < 5; r++) {
            float rp = finder_reticle_radius_px(diameters[r], 10.0f);
            CHECK(NEAR(rp, radii_px[r]));
            int pn = finder_reticle_circle_points(ax, ay, rp, 128,
                                                  fx, fy, 128);
            CHECK(pn == 128);
            for (int i = 0; i < pn; i++) {
                float sx = 0.0f, sy = 0.0f;
                CHECK(finder_coords_frame_to_screen(&v, &tr, fx[i], fy[i], &sx, &sy));
                float ddx = sx - asx, ddy = sy - asy;
                float rd = sqrtf(ddx * ddx + ddy * ddy);
                CHECK(NEAR(rd, rp * unit));
                float bx = 0.0f, by = 0.0f;
                CHECK(finder_coords_screen_to_frame(&v, &tr, sx, sy, &bx, &by));
                CHECK(NEAR(bx, fx[i]) && NEAR(by, fy[i]));
            }
        }
    }

    /* 2. Pan moves the ring with the image; frame-space radius is unchanged. */
    {
        finder_view_t v = make_view(0, false, false, 1280, 960, 960, 720,
                                    720.0f, 540.0f, 2.0f, 40.0f, -25.0f);
        v.optical_axis_set = true;
        v.optical_axis_x = 500.0f;
        v.optical_axis_y = 400.0f;
        finder_transform_t tr;
        finder_coords_compute(&v, &tr);
        float rp = finder_reticle_radius_px(0.5f, 10.0f);
        int pn = finder_reticle_circle_points(500.0f, 400.0f, rp, 128,
                                              fx, fy, 128);
        CHECK(pn == 128);
        int n = finder_fov_polyline_to_screen(&v, &tr, fx, fy, pn, segs, 384,
                                              &visible, &exceeds);
        CHECK(n > 0 && visible);
        float cxp = 0.0f, cyp = 0.0f;
        CHECK(finder_coords_frame_to_screen(&v, &tr, 500.0f, 400.0f, &cxp, &cyp));
        float ux = 0.0f, uy = 0.0f;
        CHECK(finder_coords_frame_to_screen(&v, &tr, 600.0f, 400.0f, &ux, &uy));
        float unit = hypotf(ux - cxp, uy - cyp) / 100.0f;
        for (int i = 0; i < n; i++) {
            float d1 = hypotf(segs[i].x1 - (cxp - v.view_x),
                              segs[i].y1 - (cyp - v.view_y));
            CHECK(NEAR(d1, rp * unit));
        }
    }

    /* 3. Every rotation/flip combination with an off-center optical axis:
     * a visible precision ring stays a circle of constant screen radius
     * around the transformed axis and all segments stay within view. */
    for (uint8_t rot = 0; rot <= 3; rot++) {
        for (int fh = 0; fh <= 1; fh++) {
            for (int fv = 0; fv <= 1; fv++) {
                finder_view_t v = make_view(rot, fh != 0, fv != 0,
                                            1280, 960, 960, 720,
                                            720.0f, 540.0f, 1.0f, 0.0f, 0.0f);
                v.optical_axis_set = true;
                v.optical_axis_x = 600.0f;
                v.optical_axis_y = 430.0f;
                finder_transform_t tr;
                finder_coords_compute(&v, &tr);
                CHECK(tr.valid);
                float rp = finder_reticle_radius_px(0.25f, 10.0f);
                int pn = finder_reticle_circle_points(600.0f, 430.0f, rp, 128,
                                                      fx, fy, 128);
                CHECK(pn == 128);
                int n = finder_fov_polyline_to_screen(&v, &tr, fx, fy, pn,
                                                      segs, 384, &visible, &exceeds);
                CHECK(n == pn && visible && !exceeds);
                float asx = 0.0f, asy = 0.0f;
                CHECK(finder_coords_frame_to_screen(&v, &tr, 600.0f, 430.0f,
                                                    &asx, &asy));
                float ux = 0.0f, uy = 0.0f;
                CHECK(finder_coords_frame_to_screen(&v, &tr, 700.0f, 430.0f,
                                                    &ux, &uy));
                float unit = hypotf(ux - asx, uy - asy) / 100.0f;
                for (int i = 0; i < n; i++) {
                    CHECK(segs[i].x1 >= -0.05f && segs[i].x1 <= v.view_w + 0.05f);
                    CHECK(segs[i].y1 >= -0.05f && segs[i].y1 <= v.view_h + 0.05f);
                    float rd = hypotf(segs[i].x1 - (asx - v.view_x),
                                      segs[i].y1 - (asy - v.view_y));
                    CHECK(NEAR(rd, rp * unit));
                }
            }
        }
    }

    /* 4. Clipping: partial ring keeps only in-viewport segments; a ring
     * entirely outside the visible image produces no segments (skip rule);
     * a huge ring enclosing the viewport is not drawn as a fake shape. */
    {
        finder_view_t v = make_view(0, false, false, 1280, 960, 960, 720,
                                    720.0f, 540.0f, 1.0f, 0.0f, 0.0f);
        finder_transform_t tr;
        finder_coords_compute(&v, &tr);
        float rp = finder_reticle_radius_px(2.0f, 10.0f); /* 360 px */
        int pn = finder_reticle_circle_points(1200.0f, 480.0f, rp, 128,
                                              fx, fy, 128);
        int n = finder_fov_polyline_to_screen(&v, &tr, fx, fy, pn, segs, 384,
                                              &visible, &exceeds);
        CHECK(n > 0 && n < pn && visible && exceeds);
        for (int i = 0; i < n; i++) {
            CHECK(segs[i].x1 >= -0.05f && segs[i].x1 <= 720.05f);
            CHECK(segs[i].y1 >= -0.05f && segs[i].y1 <= 540.05f);
        }
        /* Circle completely outside the frame. */
        pn = finder_reticle_circle_points(-3000.0f, -3000.0f, 180.0f, 128,
                                          fx, fy, 128);
        n = finder_fov_polyline_to_screen(&v, &tr, fx, fy, pn, segs, 384,
                                          &visible, &exceeds);
        CHECK(n == 0 && !visible);
        /* Huge ring (4 deg) whose circumference lies beyond the viewport:
         * every sampled edge clips away, never shrunk to fit. */
        rp = finder_reticle_radius_px(4.0f, 10.0f); /* 720 px frame -> 540 screen */
        pn = finder_reticle_circle_points(640.0f, 480.0f, 3000.0f, 128,
                                          fx, fy, 128);
        (void)rp;
        n = finder_fov_polyline_to_screen(&v, &tr, fx, fy, pn, segs, 384,
                                          &visible, &exceeds);
        CHECK(n == 0 && !visible);
    }

    /* 5. Non-square image / black-bar viewport: letterbox bars are never
     * painted; clipped rings stay inside the visible image rectangle. */
    {
        finder_view_t v = make_view(0, false, false, 1280, 960, 960, 720,
                                    720.0f, 720.0f, 1.0f, 0.0f, 0.0f);
        finder_transform_t tr;
        finder_coords_compute(&v, &tr);
        CHECK(tr.valid);
        /* fit=0.75 -> image is 720x540 centered vertically in 720 high view:
         * preview-local image rect y in [90, 630]. */
        float iy0 = (tr.img_top - v.view_y);
        float iy1 = iy0 + v.img_h * tr.scale;
        CHECK(NEAR(iy0, 90.0f) && NEAR(iy1, 630.0f));
        /* Ring near the bottom edge crosses into the bottom bar. */
        float rp = finder_reticle_radius_px(2.0f, 10.0f); /* 360 px -> 270 px */
        int pn = finder_reticle_circle_points(640.0f, 900.0f, rp, 128,
                                              fx, fy, 128);
        int n = finder_fov_polyline_to_screen(&v, &tr, fx, fy, pn, segs, 384,
                                              &visible, &exceeds);
        CHECK(n > 0 && visible && exceeds);
        for (int i = 0; i < n; i++) {
            CHECK(segs[i].y1 >= iy0 - 0.05f && segs[i].y1 <= iy1 + 0.05f);
            CHECK(segs[i].y2 >= iy0 - 0.05f && segs[i].y2 <= iy1 + 0.05f);
            CHECK(segs[i].x1 >= -0.05f && segs[i].x1 <= 720.05f);
            CHECK(segs[i].x2 >= -0.05f && segs[i].x2 <= 720.05f);
        }
    }

    if (failures == 0) {
        printf("finder_angular_reticle: all checks passed\n");
        return 0;
    }
    printf("finder_angular_reticle: %d failure(s)\n", failures);
    return 1;
}
