/* Host tests for Phase 08 target lock ring/status/format/hit helpers and
 * display-transform invariance of the locked target pixel. */
#include "finder_lock.h"
#include "finder_coords.h"
#include "finder_orientation.h"
#include "finder_reticle.h"
#include "finder_overlay.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

static int failures = 0;
#define CHECK(cond) do { \
    if (!(cond)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); failures++; } \
} while (0)
#define NEAR(a, b) (fabsf((float)(a) - (float)(b)) < 0.02f)

int main(void)
{
    int idx = -99;

    /* 1. Strict ring containment and active-set classification. */
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_PRECISION, 4.0f) == 0);
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_PRECISION, 10.0f) == 1);
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_PRECISION, 22.0f) == 2);
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_PRECISION, 40.0f) == -1);
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_TELRAD, 10.0f) == 0);
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_TELRAD, 22.0f) == 1);
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_TELRAD, 80.0f) == 2);
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_TELRAD, 150.0f) == -1);
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_OFF, 4.0f) == -2);
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_CROSSHAIR, 4.0f) == -2);

    /* Exact boundaries: radii are diameter*30 arcmin. */
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_PRECISION, 7.5f) == 0);
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_PRECISION, 15.0f) == 1);
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_PRECISION, 30.0f) == 2);
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_PRECISION, 30.1f) == -1);
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_TELRAD, 15.0f) == 0);
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_TELRAD, 60.0f) == 1);
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_TELRAD, 120.0f) == 2);
    CHECK(finder_lock_ring_strict(FINDER_PREFS_RETICLE_TELRAD, 120.1f) == -1);

    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_PRECISION, 4.0f, &idx) == FINDER_LOCK_RING_WITHIN && idx == 0);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_PRECISION, 10.0f, &idx) == FINDER_LOCK_RING_WITHIN && idx == 1);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_PRECISION, 22.0f, &idx) == FINDER_LOCK_RING_WITHIN && idx == 2);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_PRECISION, 40.0f, &idx) == FINDER_LOCK_RING_OUTSIDE && idx == -1);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_TELRAD, 10.0f, &idx) == FINDER_LOCK_RING_WITHIN && idx == 0);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_TELRAD, 22.0f, &idx) == FINDER_LOCK_RING_WITHIN && idx == 1);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_TELRAD, 80.0f, &idx) == FINDER_LOCK_RING_WITHIN && idx == 2);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_TELRAD, 150.0f, &idx) == FINDER_LOCK_RING_OUTSIDE && idx == -1);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_OFF, 4.0f, &idx) == FINDER_LOCK_RING_NONE && idx == -1);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_CROSSHAIR, 4.0f, &idx) == FINDER_LOCK_RING_NONE && idx == -1);

    /* Near-boundary UI deadband: exact boundaries are Near; values within
     * 0.5' on either side stay Near (no Within/next-ring bounce). */
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_PRECISION, 7.5f, &idx) == FINDER_LOCK_RING_NEAR && idx == 0);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_PRECISION, 15.0f, &idx) == FINDER_LOCK_RING_NEAR && idx == 1);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_PRECISION, 30.0f, &idx) == FINDER_LOCK_RING_NEAR && idx == 2);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_TELRAD, 60.0f, &idx) == FINDER_LOCK_RING_NEAR && idx == 1);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_TELRAD, 120.0f, &idx) == FINDER_LOCK_RING_NEAR && idx == 2);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_PRECISION, 7.3f, &idx) == FINDER_LOCK_RING_NEAR && idx == 0);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_PRECISION, 7.7f, &idx) == FINDER_LOCK_RING_NEAR && idx == 0);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_PRECISION, 8.1f, &idx) == FINDER_LOCK_RING_WITHIN && idx == 1);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_TELRAD, 120.6f, &idx) == FINDER_LOCK_RING_OUTSIDE && idx == -1);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_TELRAD, 0.0f, &idx) == FINDER_LOCK_RING_WITHIN && idx == 0);
    CHECK(finder_lock_ring_classify(FINDER_PREFS_RETICLE_TELRAD, NAN, &idx) == FINDER_LOCK_RING_NONE);

    /* 2. Effective status separates identity, scale/position validity and
     * calibration, and hides old offsets on disconnect/stale/profile change. */
    CHECK(finder_lock_effective(true, "FRESH", true, true, true, true,
                                "OFFSET", 8.6f) == FINDER_LOCK_STATUS_OFFSET);
    CHECK(finder_lock_effective(true, "FRESH", true, true, true, true,
                                "OFFSET", 0.4f) == FINDER_LOCK_STATUS_NEAR_CENTER);
    CHECK(finder_lock_effective(true, "FRESH", true, true, true, false,
                                "UNCALIBRATED", 8.6f) == FINDER_LOCK_STATUS_UNCALIBRATED);
    CHECK(finder_lock_effective(true, "STALE", true, true, true, true,
                                "OFFSET", 8.6f) == FINDER_LOCK_STATUS_SOLVE_REQUIRED);
    CHECK(finder_lock_effective(true, "FAILED", true, true, true, true,
                                "OFFSET", 8.6f) == FINDER_LOCK_STATUS_SOLVE_REQUIRED);
    CHECK(finder_lock_effective(true, "SOLVING", true, true, true, true,
                                "OFFSET", 8.6f) == FINDER_LOCK_STATUS_SOLVE_REQUIRED);
    CHECK(finder_lock_effective(true, "UNKNOWN", true, true, true, true,
                                "OFFSET", 8.6f) == FINDER_LOCK_STATUS_POSITION_UNCERTAIN);
    CHECK(finder_lock_effective(true, "NO_SOLUTION", true, true, false, false,
                                "SOLVE_REQUIRED", 0.0f) == FINDER_LOCK_STATUS_SOLVE_REQUIRED);
    CHECK(finder_lock_effective(true, "FRESH", false, true, true, true,
                                "OFFSET", 8.6f) == FINDER_LOCK_STATUS_POSITION_UNCERTAIN);
    CHECK(finder_lock_effective(true, "FRESH", true, false, true, true,
                                "OFFSET", 8.6f) == FINDER_LOCK_STATUS_POSITION_UNCERTAIN);
    CHECK(finder_lock_effective(false, "FRESH", true, true, true, true,
                                "OFFSET", 8.6f) == FINDER_LOCK_STATUS_POSITION_UNCERTAIN);
    CHECK(finder_lock_effective(true, "FRESH", true, true, false, false,
                                "POSITION_UNCERTAIN", 0.0f) == FINDER_LOCK_STATUS_POSITION_UNCERTAIN);
    CHECK(finder_lock_effective(true, "FRESH", true, true, true, false,
                                "POSITION_UNCERTAIN", 0.0f) == FINDER_LOCK_STATUS_POSITION_UNCERTAIN);
    CHECK(finder_lock_effective(true, "FRESH", true, true, true, true,
                                "OFFSET", NAN) == FINDER_LOCK_STATUS_POSITION_UNCERTAIN);
    CHECK(finder_lock_effective(true, "FRESH", true, true, true, true,
                                "", 8.6f) == FINDER_LOCK_STATUS_POSITION_UNCERTAIN);

    /* 3. Display formatting (high-precision input -> bounded UI digits). */
    char buf[128];
    finder_lock_format_offset(0.0f, buf, sizeof(buf));
    CHECK(strcmp(buf, "Offset <1\xE2\x80\xB2") == 0);
    finder_lock_format_offset(0.95f, buf, sizeof(buf));
    CHECK(strcmp(buf, "Offset <1\xE2\x80\xB2") == 0);
    finder_lock_format_offset(8.6f, buf, sizeof(buf));
    CHECK(strcmp(buf, "Offset 8.6\xE2\x80\xB2") == 0);
    finder_lock_format_offset(45.0f, buf, sizeof(buf));
    CHECK(strcmp(buf, "Offset 45.0\xE2\x80\xB2") == 0);
    finder_lock_format_offset(74.4f, buf, sizeof(buf));
    CHECK(strcmp(buf, "Offset 1.24\xC2\xB0") == 0);
    finder_lock_format_offset(150.0f, buf, sizeof(buf));
    CHECK(strcmp(buf, "Offset 2.50\xC2\xB0") == 0);
    finder_lock_format_offset(-1.0f, buf, sizeof(buf));
    CHECK(buf[0] == '\0');
    finder_lock_format_offset(NAN, buf, sizeof(buf));
    CHECK(buf[0] == '\0');

    finder_lock_format_ring(FINDER_PREFS_RETICLE_PRECISION, 4.0f, buf, sizeof(buf));
    CHECK(strcmp(buf, "Within 0.25\xC2\xB0 ring") == 0);
    finder_lock_format_ring(FINDER_PREFS_RETICLE_PRECISION, 10.0f, buf, sizeof(buf));
    CHECK(strcmp(buf, "Within 0.5\xC2\xB0 ring") == 0);
    finder_lock_format_ring(FINDER_PREFS_RETICLE_PRECISION, 22.0f, buf, sizeof(buf));
    CHECK(strcmp(buf, "Within 1\xC2\xB0 ring") == 0);
    finder_lock_format_ring(FINDER_PREFS_RETICLE_PRECISION, 40.0f, buf, sizeof(buf));
    CHECK(strcmp(buf, "Outside 1\xC2\xB0 ring") == 0);
    finder_lock_format_ring(FINDER_PREFS_RETICLE_TELRAD, 10.0f, buf, sizeof(buf));
    CHECK(strcmp(buf, "Within 0.5\xC2\xB0 ring") == 0);
    finder_lock_format_ring(FINDER_PREFS_RETICLE_TELRAD, 22.0f, buf, sizeof(buf));
    CHECK(strcmp(buf, "Within 2\xC2\xB0 ring") == 0);
    finder_lock_format_ring(FINDER_PREFS_RETICLE_TELRAD, 80.0f, buf, sizeof(buf));
    CHECK(strcmp(buf, "Within 4\xC2\xB0 ring") == 0);
    finder_lock_format_ring(FINDER_PREFS_RETICLE_TELRAD, 150.0f, buf, sizeof(buf));
    CHECK(strcmp(buf, "Outside 4\xC2\xB0 ring") == 0);
    finder_lock_format_ring(FINDER_PREFS_RETICLE_TELRAD, 15.0f, buf, sizeof(buf));
    CHECK(strcmp(buf, "Near 0.5\xC2\xB0 ring") == 0);
    finder_lock_format_ring(FINDER_PREFS_RETICLE_CROSSHAIR, 22.0f, buf, sizeof(buf));
    CHECK(buf[0] == '\0');
    finder_lock_format_ring(FINDER_PREFS_RETICLE_OFF, 22.0f, buf, sizeof(buf));
    CHECK(buf[0] == '\0');

    finder_lock_format_summary("M82", FINDER_LOCK_STATUS_OFFSET, 8.6f,
                               FINDER_PREFS_RETICLE_TELRAD, true, buf, sizeof(buf));
    CHECK(strcmp(buf, "M82  Offset 8.6\xE2\x80\xB2  Within 0.5\xC2\xB0 ring") == 0);
    finder_lock_format_summary("M82", FINDER_LOCK_STATUS_OFFSET, 8.6f,
                               FINDER_PREFS_RETICLE_CROSSHAIR, true, buf, sizeof(buf));
    CHECK(strcmp(buf, "M82  Offset 8.6\xE2\x80\xB2") == 0);
    finder_lock_format_summary("M42", FINDER_LOCK_STATUS_NEAR_CENTER, 0.6f,
                               FINDER_PREFS_RETICLE_PRECISION, true, buf, sizeof(buf));
    CHECK(strcmp(buf, "M42  Offset <1\xE2\x80\xB2  Near center  Within 0.25\xC2\xB0 ring") == 0);
    finder_lock_format_summary("M82", FINDER_LOCK_STATUS_OFFSET, 150.0f,
                               FINDER_PREFS_RETICLE_TELRAD, false, buf, sizeof(buf));
    CHECK(strcmp(buf, "M82  Offset 2.50\xC2\xB0  Outside 4\xC2\xB0 ring  Outside finder") == 0);
    finder_lock_format_summary("M82", FINDER_LOCK_STATUS_SOLVE_REQUIRED, 0.0f,
                               FINDER_PREFS_RETICLE_TELRAD, false, buf, sizeof(buf));
    CHECK(strcmp(buf, "M82  Solve required") == 0);
    finder_lock_format_summary("M82", FINDER_LOCK_STATUS_POSITION_UNCERTAIN, 0.0f,
                               FINDER_PREFS_RETICLE_TELRAD, false, buf, sizeof(buf));
    CHECK(strcmp(buf, "M82  Position uncertain") == 0);
    finder_lock_format_summary("M82", FINDER_LOCK_STATUS_UNCALIBRATED, 0.0f,
                               FINDER_PREFS_RETICLE_TELRAD, true, buf, sizeof(buf));
    CHECK(strcmp(buf, "M82  Uncalibrated") == 0);
    CHECK(strcmp(finder_lock_status_text(FINDER_LOCK_STATUS_NEAR_CENTER), "Near center") == 0);

    finder_lock_secondary_name("M82", "M82 / Cigar Galaxy", buf, sizeof(buf));
    CHECK(strcmp(buf, "Cigar Galaxy") == 0);
    finder_lock_secondary_name("Sirius", "Sirius", buf, sizeof(buf));
    CHECK(buf[0] == '\0');
    finder_lock_secondary_name("HR 2491", "Sirius", buf, sizeof(buf));
    CHECK(strcmp(buf, "Sirius") == 0);
    finder_lock_secondary_name("M82", NULL, buf, sizeof(buf));
    CHECK(buf[0] == '\0');

    /* 4. Label placement avoids the bracket center, stays inside the visible
     * image rectangle and viewport, and falls back to other sides. */
    int lx = 0, ly = 0;
    CHECK(finder_lock_label_box(300, 200, 24, 16, 0, 0, 720, 540, 720, 540, &lx, &ly));
    CHECK(lx == 300 + FINDER_LOCK_BRACKET_HALF_PX + FINDER_LOCK_LABEL_GAP_PX);
    CHECK(ly == 200 - 8);
    CHECK(!(lx <= 300 + FINDER_LOCK_BRACKET_HALF_PX && lx + 24 >= 300 - FINDER_LOCK_BRACKET_HALF_PX &&
             ly <= 200 + FINDER_LOCK_BRACKET_HALF_PX && ly + 16 >= 200 - FINDER_LOCK_BRACKET_HALF_PX));
    CHECK(finder_lock_label_box(700, 200, 40, 16, 0, 0, 720, 540, 720, 540, &lx, &ly));
    CHECK(lx == 700 - FINDER_LOCK_BRACKET_HALF_PX - FINDER_LOCK_LABEL_GAP_PX - 40);
    CHECK(finder_lock_label_box(300, 10, 40, 16, 0, 0, 720, 540, 720, 540, &lx, &ly));
    CHECK(lx == 300 + FINDER_LOCK_BRACKET_HALF_PX + FINDER_LOCK_LABEL_GAP_PX && ly == 2);
    CHECK(finder_lock_label_box(300, 10, 400, 16, 0, 0, 720, 540, 720, 540, &lx, &ly));
    CHECK(lx == 100 && ly == 10 + FINDER_LOCK_BRACKET_HALF_PX + FINDER_LOCK_LABEL_GAP_PX);
    CHECK(!finder_lock_label_box(10, 10, 40, 16, 0, 0, 40, 40, 40, 40, &lx, &ly));

    /* 5. Touch selection: label hit wins even outside marker radius; nearby
     * markers are returned nearest-first so ambiguity opens a candidate list. */
    finder_lock_hit_target_t items[3];
    memset(items, 0, sizeof(items));
    items[0].has_marker = true; items[0].marker_x = 100; items[0].marker_y = 100;
    items[0].has_label = true; items[0].label_x = 300; items[0].label_y = 100;
    items[0].label_w = 40; items[0].label_h = 16;
    items[1].has_marker = true; items[1].marker_x = 110; items[1].marker_y = 100;
    items[2].has_marker = true; items[2].marker_x = 300; items[2].marker_y = 300;
    int hits[4];
    CHECK(finder_lock_hit_test(items, 3, 320, 108, FINDER_LOCK_TOUCH_RADIUS_PX, hits, 4) == 1 && hits[0] == 0);
    CHECK(finder_lock_hit_test(items, 3, 104, 100, FINDER_LOCK_TOUCH_RADIUS_PX, hits, 4) == 2 &&
          hits[0] == 0 && hits[1] == 1);
    CHECK(finder_lock_hit_test(items, 3, 296, 98, FINDER_LOCK_TOUCH_RADIUS_PX, hits, 4) == 1 && hits[0] == 0);
    CHECK(finder_lock_hit_test(items, 3, 500, 500, FINDER_LOCK_TOUCH_RADIUS_PX, hits, 4) == 0);
    /* Enlarged 4-inch touch radius: 20 px from a 7 px marker still selects. */
    CHECK(finder_lock_hit_test(items, 3, 128, 100, FINDER_LOCK_TOUCH_RADIUS_PX, hits, 4) == 1 && hits[0] == 1);

    /* 6. Display transforms never change the true-sky offset; the target
     * pixel follows finder_coords for every rotation/flip/zoom/pan. */
    for (uint8_t rot = 0; rot <= 3; rot++) {
        for (int fh = 0; fh <= 1; fh++) {
            for (int fv = 0; fv <= 1; fv++) {
                for (int zi = 0; zi < 3; zi++) {
                    const float zooms[3] = {1.0f, 2.0f, 4.0f};
                    finder_view_t v;
                    memset(&v, 0, sizeof(v));
                    v.frame_w = 1280.0f; v.frame_h = 960.0f;
                    finder_orientation_t o = {.rotation = rot,
                                              .flip_h = fh != 0,
                                              .flip_v = fv != 0};
                    int ow = 0, oh = 0;
                    finder_orient_dims(960, 720, &o, &ow, &oh);
                    v.img_w = (float)ow; v.img_h = (float)oh;
                    v.view_x = 0.0f; v.view_y = 52.0f;
                    v.view_w = 720.0f; v.view_h = 540.0f;
                    v.zoom = zooms[zi];
                    v.pan_x = (zi == 2) ? 30.0f : (zi == 1 ? -20.0f : 0.0f);
                    v.pan_y = (zi == 2) ? -25.0f : (zi == 1 ? 15.0f : 0.0f);
                    v.orientation_rotation = rot;
                    v.orientation_flip_h = fh != 0;
                    v.orientation_flip_v = fv != 0;
                    v.optical_axis_set = true;
                    v.optical_axis_x = 700.0f;
                    v.optical_axis_y = 420.0f;
                    finder_transform_t tr;
                    finder_coords_compute(&v, &tr);
                    CHECK(tr.valid);
                    float sx = 0.0f, sy = 0.0f, fx = 0.0f, fy = 0.0f;
                    CHECK(finder_coords_frame_to_screen(&v, &tr, 820.0f, 500.0f, &sx, &sy));
                    CHECK(finder_coords_screen_to_frame(&v, &tr, sx, sy, &fx, &fy));
                    CHECK(NEAR(fx, 820.0f) && NEAR(fy, 500.0f));
                    /* Host offset/ring text stays identical for all states. */
                    char out[96];
                    finder_lock_format_summary("M82", FINDER_LOCK_STATUS_OFFSET,
                                               8.6f, FINDER_PREFS_RETICLE_TELRAD,
                                               true, out, sizeof(out));
                    CHECK(strcmp(out, "M82  Offset 8.6\xE2\x80\xB2  Within 0.5\xC2\xB0 ring") == 0);
                }
            }
        }
    }

    /* 7. Normal overlay layout skips nothing itself but honours the locked
     * target keepout and reports the input source index for hit metadata. */
    {
        finder_view_t v2;
        memset(&v2, 0, sizeof(v2));
        v2.frame_w = 1280.0f; v2.frame_h = 960.0f;
        v2.img_w = 1280.0f; v2.img_h = 960.0f;
        v2.view_x = 0.0f; v2.view_y = 0.0f;
        v2.view_w = 720.0f; v2.view_h = 540.0f;
        v2.zoom = 1.0f;
        finder_overlay_target_t ot;
        memset(&ot, 0, sizeof(ot));
        snprintf(ot.name, sizeof(ot.name), "M82 / Cigar Galaxy");
        ot.frame_x = 640.0f; ot.frame_y = 480.0f;
        ot.mag = 8.4f; ot.priority_rank = 0; ot.valid = true;
        finder_overlay_placement_t pl;
        int n1 = finder_overlay_layout(&v2, &ot, 1, 1, &pl, 1);
        CHECK(n1 == 1);
        CHECK(pl.show_marker);
        CHECK(pl.show_label);
        CHECK(pl.source_index == 0);
        CHECK(pl.label_x >= 0.0f && pl.label_y >= 0.0f);
        /* Keepout covering the entire viewport suppresses the ordinary label
         * while keeping its marker; the locked label remains the priority. */
        finder_overlay_rect_t block = {0.0f, 0.0f, 720.0f, 540.0f};
        finder_overlay_placement_t pl2[2];
        int n2 = finder_overlay_layout_avoiding(&v2, &ot, 1, 1, &block, 1,
                                                pl2, 2);
        CHECK(n2 == 1);
        CHECK(pl2[0].show_marker);
        CHECK(!pl2[0].show_label);
        CHECK(pl2[0].source_index == 0);
        /* Keepout only around the default right-side label makes layout pick
         * another free side instead of overlapping the locked label. */
        finder_overlay_rect_t right_block = {pl.label_x, pl.label_y,
                                             pl.label_w, pl.label_h};
        int n3 = finder_overlay_layout_avoiding(&v2, &ot, 1, 1, &right_block, 1,
                                                pl2, 2);
        CHECK(n3 == 1);
        CHECK(pl2[0].show_label);
        CHECK(!(pl2[0].label_x < right_block.x + right_block.w &&
                pl2[0].label_x + pl2[0].label_w > right_block.x &&
                pl2[0].label_y < right_block.y + right_block.h &&
                pl2[0].label_y + pl2[0].label_h > right_block.y));
    }

    if (failures == 0) {
        printf("finder_lock: all checks passed\n");
        return 0;
    }
    printf("finder_lock: %d failure(s)\n", failures);
    return 1;
}
