#include <assert.h>
#include <math.h>
#include <stdio.h>

#include "finder_calibration.h"

static int near(float a, float b, float eps)
{
    return fabsf(a - b) <= eps;
}

int main(void)
{
    /* Camera frame 1280x960 shown as 720x540 preview at 1x in a 720x540 view. */
    finder_view_t view = {0};
    view.frame_w = 1280.0f;
    view.frame_h = 960.0f;
    view.img_w = 720.0f;
    view.img_h = 540.0f;
    view.view_x = 0.0f;
    view.view_y = 0.0f;
    view.view_w = 720.0f;
    view.view_h = 540.0f;
    view.zoom = 1.0f;

    const float point_x = 700.0f;  /* known off-centre camera-frame point */
    const float point_y = 520.0f;

    /* 1x */
    finder_transform_t tr;
    finder_coords_compute(&view, &tr);
    assert(tr.valid);
    float sx = 0.0f, sy = 0.0f;
    assert(finder_cal_frame_to_screen(&view, &tr, point_x, point_y, &sx, &sy));
    assert(near(sx, 393.75f, 0.01f));
    assert(near(sy, 292.5f, 0.01f));

    /* 2x and 4x zoom around the viewport centre; the frame point is invariant. */
    view.zoom = 2.0f;
    finder_coords_compute(&view, &tr);
    assert(finder_cal_frame_to_screen(&view, &tr, point_x, point_y, &sx, &sy));
    assert(near(sx, 427.5f, 0.01f));
    assert(near(sy, 315.0f, 0.01f));
    view.zoom = 4.0f;
    finder_coords_compute(&view, &tr);
    assert(finder_cal_frame_to_screen(&view, &tr, point_x, point_y, &sx, &sy));
    assert(near(sx, 495.0f, 0.01f));
    assert(near(sy, 360.0f, 0.01f));

    /* Pan shifts the rendered position but never the stored camera point. */
    view.pan_x = 30.0f;
    view.pan_y = -20.0f;
    finder_coords_compute(&view, &tr);
    float px = 0.0f, py = 0.0f;
    assert(finder_cal_frame_to_screen(&view, &tr, point_x, point_y, &px, &py));
    assert(near(px, 525.0f, 0.01f));
    assert(near(py, 340.0f, 0.01f));

    /* Selecting the star on screen maps back to the same camera-frame point
     * at every zoom/pan and never stores screen pixels. */
    assert(finder_cal_select_screen(&view, &tr, px, py, &sx, &sy));
    assert(near(sx, point_x, 0.05f));
    assert(near(sy, point_y, 0.05f));
    view.zoom = 1.0f;
    view.pan_x = 0.0f;
    view.pan_y = 0.0f;
    finder_coords_compute(&view, &tr);
    assert(finder_cal_select_screen(&view, &tr, 393.75f, 292.5f, &sx, &sy));
    assert(near(sx, point_x, 0.05f));
    assert(near(sy, point_y, 0.05f));

    /* Black-bar / outside-image touches are ignored. */
    assert(!finder_cal_select_screen(&view, &tr, -5.0f, 100.0f, &sx, &sy));
    assert(!finder_cal_select_screen(&view, &tr, 100.0f, 600.0f, &sx, &sy));

    /* Centre and clamping. */
    assert(finder_cal_center(1280.0f, 960.0f, &sx, &sy));
    assert(near(sx, 640.0f, 0.001f) && near(sy, 480.0f, 0.001f));
    assert(finder_cal_clamp_point(1280.0f, 960.0f, -10.0f, 2000.0f, &sx, &sy));
    assert(near(sx, 0.0f, 0.001f) && near(sy, 960.0f, 0.001f));
    assert(!finder_cal_clamp_point(0.0f, 960.0f, 1.0f, 2.0f, &sx, &sy));
    assert(!finder_cal_clamp_point(1280.0f, 960.0f, NAN, 2.0f, &sx, &sy));

    /* Small-step direction fine tune clamps inside the frame. */
    assert(finder_cal_fine_tune(1280.0f, 960.0f, 1279.5f, 10.0f,
                                FINDER_CAL_FINE_STEP_FRAME, 0.0f, &sx, &sy));
    assert(near(sx, 1280.0f, 0.001f) && near(sy, 10.0f, 0.001f));
    assert(finder_cal_fine_tune(1280.0f, 960.0f, 700.0f, 520.0f,
                                FINDER_CAL_FINE_STEP_FRAME, -FINDER_CAL_FINE_STEP_FRAME,
                                &sx, &sy));
    assert(near(sx, 702.0f, 0.001f) && near(sy, 518.0f, 0.001f));

    /* Centered 4:3 image in a square viewport leaves black bars; taps there
     * do not pick a point. */
    finder_view_t square = view;
    square.view_y = 0.0f;
    square.view_h = 720.0f;
    finder_coords_compute(&square, &tr);
    assert(tr.valid);
    assert(finder_cal_frame_to_screen(&square, &tr, 640.0f, 480.0f, &sx, &sy));
    assert(near(sx, 360.0f, 0.01f) && near(sy, 360.0f, 0.01f));
    assert(!finder_cal_select_screen(&square, &tr, 360.0f, 10.0f, &sx, &sy));
    assert(finder_cal_select_screen(&square, &tr, 360.0f, 360.0f, &sx, &sy));
    assert(near(sx, 640.0f, 0.05f) && near(sy, 480.0f, 0.05f));

    printf("finder_calibration: all checks passed\n");
    return 0;
}
