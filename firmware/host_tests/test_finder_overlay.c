/* Host unit tests for smart overlay selection/layout. */
#include "finder_overlay.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

static int failures = 0;
#define CHECK(cond) do { \
    if (!(cond)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); failures++; } \
} while (0)
#define NEAR(a, b) (fabsf((float)(a) - (float)(b)) < 0.01f)

static finder_view_t view_720(void)
{
    finder_view_t v = {0};
    v.frame_w = 1280.0f; v.frame_h = 960.0f;
    v.img_w = 960.0f; v.img_h = 720.0f;
    v.view_x = 0.0f; v.view_y = 52.0f;
    v.view_w = 720.0f; v.view_h = 540.0f;
    v.zoom = 1.0f;
    return v;
}

static finder_overlay_target_t tgt(const char *name, float fx, float fy,
                                   uint8_t rank, float mag)
{
    finder_overlay_target_t t = {0};
    snprintf(t.name, sizeof(t.name), "%s", name);
    t.frame_x = fx; t.frame_y = fy; t.priority_rank = rank; t.mag = mag;
    t.valid = true;
    return t;
}

int main(void)
{
    CHECK(finder_overlay_max_for_density(0) == 3);
    CHECK(finder_overlay_max_for_density(1) == 8);
    CHECK(finder_overlay_max_for_density(2) == 32);

    /* 1. Priority ordering: category first, then distance to optical axis. */
    finder_overlay_target_t ts[6];
    ts[0] = tgt("StarNear", 645.0f, 480.0f, 2, 3.0f);
    ts[1] = tgt("DeepFar", 100.0f, 100.0f, 1, 8.0f);
    ts[2] = tgt("MessierFar", 1000.0f, 800.0f, 0, 5.0f);
    ts[3] = tgt("MessierNear", 700.0f, 520.0f, 0, 6.0f);
    ts[4] = tgt("DeepNear", 620.0f, 460.0f, 1, 9.0f);
    ts[5] = tgt("Star", 650.0f, 490.0f, 2, 4.0f);
    finder_view_t v = view_720();
    finder_overlay_placement_t out[FINDER_OVERLAY_MAX_TARGETS];
    int n = finder_overlay_layout(&v, ts, 6, 1, out, FINDER_OVERLAY_MAX_TARGETS);
    CHECK(n == 6);
    CHECK(strcmp(out[0].name, "MessierNear") == 0);
    CHECK(strcmp(out[1].name, "MessierFar") == 0);
    CHECK(strcmp(out[2].name, "DeepNear") == 0);
    CHECK(strcmp(out[3].name, "DeepFar") == 0);
    CHECK(strcmp(out[4].name, "StarNear") == 0);
    CHECK(strcmp(out[5].name, "Star") == 0);
    for (int i = 0; i < n; i++) CHECK(out[i].show_marker);

    /* 2. Density caps: Minimal 3, Normal 8, Explore 32. */
    finder_overlay_target_t many[40];
    for (int i = 0; i < 40; i++) {
        many[i] = tgt("T", 100.0f + (float)(i % 8) * 140.0f,
                      100.0f + (float)(i / 8) * 170.0f,
                      (uint8_t)(i % 3), 5.0f + (float)i);
    }
    CHECK(finder_overlay_layout(&v, many, 40, 0, out, FINDER_OVERLAY_MAX_TARGETS) == 3);
    CHECK(finder_overlay_layout(&v, many, 40, 1, out, FINDER_OVERLAY_MAX_TARGETS) == 8);
    CHECK(finder_overlay_layout(&v, many, 40, 2, out, FINDER_OVERLAY_MAX_TARGETS) == 32);
    /* Default Normal cap is 8. */
    CHECK(finder_overlay_layout(&v, many, 40, 1, out, 10) == 8);

    /* 3. Off-screen targets are dropped before the density cap. */
    finder_overlay_target_t offs[5];
    offs[0] = tgt("OffL", -200.0f, 480.0f, 0, 1.0f);
    offs[1] = tgt("OffR", 1600.0f, 480.0f, 0, 1.0f);
    offs[2] = tgt("In1", 600.0f, 450.0f, 2, 5.0f);
    offs[3] = tgt("In2", 700.0f, 500.0f, 2, 5.0f);
    offs[4] = tgt("In3", 500.0f, 550.0f, 2, 5.0f);
    n = finder_overlay_layout(&v, offs, 5, 0, out, FINDER_OVERLAY_MAX_TARGETS);
    CHECK(n == 3);
    for (int i = 0; i < n; i++) CHECK(strncmp(out[i].name, "Off", 3) != 0);
    finder_overlay_target_t invalid = tgt("Bad", 640.0f, 480.0f, 0, 1.0f);
    invalid.valid = false;
    CHECK(finder_overlay_layout(&v, &invalid, 1, 2, out, FINDER_OVERLAY_MAX_TARGETS) == 0);

    /* 4. Label collision: three co-located targets get at most two labels
     * (left/right sides); the lowest-priority label is hidden while all
     * markers stay visible. */
    finder_overlay_target_t triple[3];
    triple[0] = tgt("MessierTop", 640.0f, 480.0f, 0, 4.0f);
    triple[1] = tgt("DeepSecond", 640.0f, 480.0f, 1, 5.0f);
    triple[2] = tgt("StarThird", 640.0f, 480.0f, 2, 6.0f);
    v.zoom = 1.0f; v.pan_x = 0.0f; v.pan_y = 0.0f;
    n = finder_overlay_layout(&v, triple, 3, 1, out, FINDER_OVERLAY_MAX_TARGETS);
    CHECK(n == 3);
    CHECK(out[0].show_label && out[1].show_label && !out[2].show_label);
    for (int i = 0; i < n; i++) CHECK(out[i].show_marker);
    /* Labels never overlap each other and never cover any marker centre. */
    for (int i = 0; i < n; i++) {
        if (!out[i].show_label) continue;
        for (int k = 0; k < n; k++) {
            if (k == i) continue;
            bool covers = out[k].screen_x >= out[i].label_x &&
                          out[k].screen_x <= out[i].label_x + out[i].label_w &&
                          out[k].screen_y >= out[i].label_y &&
                          out[k].screen_y <= out[i].label_y + out[i].label_h;
            CHECK(!covers);
        }
        for (int k = i + 1; k < n; k++) {
            if (!out[k].show_label) continue;
            bool overlap = out[i].label_x < out[k].label_x + out[k].label_w &&
                           out[i].label_x + out[i].label_w > out[k].label_x &&
                           out[i].label_y < out[k].label_y + out[k].label_h &&
                           out[i].label_y + out[i].label_h > out[k].label_y;
            CHECK(!overlap);
        }
    }

    /* 5. Zoom lets more labels appear in a small cluster. */
    finder_overlay_target_t cluster[4];
    cluster[0] = tgt("MessierClusterA", 640.0f, 480.0f, 0, 4.0f);
    cluster[1] = tgt("MessierClusterB", 660.0f, 480.0f, 1, 5.0f);
    cluster[2] = tgt("MessierClusterC", 640.0f, 500.0f, 1, 6.0f);
    cluster[3] = tgt("MessierClusterD", 660.0f, 500.0f, 2, 7.0f);
    v.zoom = 1.0f; v.pan_x = 0.0f; v.pan_y = 0.0f;
    n = finder_overlay_layout(&v, cluster, 4, 2, out, FINDER_OVERLAY_MAX_TARGETS);
    int labels_1x = 0;
    for (int i = 0; i < n; i++) labels_1x += out[i].show_label ? 1 : 0;
    CHECK(labels_1x >= 1 && labels_1x < 4);
    v.zoom = 4.0f;
    n = finder_overlay_layout(&v, cluster, 4, 2, out, FINDER_OVERLAY_MAX_TARGETS);
    int labels_4x = 0;
    for (int i = 0; i < n; i++) labels_4x += out[i].show_label ? 1 : 0;
    CHECK(labels_4x > labels_1x);
    CHECK(labels_4x == 4);

    /* 6. Right-edge label flips/stays inside the viewport. */
    finder_overlay_target_t edge = tgt("EdgeTarget", 1270.0f, 480.0f, 0, 3.0f);
    v.zoom = 1.0f; v.pan_x = 0.0f; v.pan_y = 0.0f;
    n = finder_overlay_layout(&v, &edge, 1, 1, out, FINDER_OVERLAY_MAX_TARGETS);
    CHECK(n == 1);
    CHECK(out[0].show_label);
    CHECK(out[0].label_x < out[0].screen_x); /* flipped to the left */
    CHECK(out[0].label_x >= v.view_x + 2.0f);
    CHECK(out[0].label_x + out[0].label_w <= v.view_x + v.view_w - 2.0f);
    CHECK(out[0].label_y >= v.view_y + 2.0f);
    CHECK(out[0].label_y + out[0].label_h <= v.view_y + v.view_h - 2.0f);

    /* 7. Pan moves markers into/out of the screen using image coordinates. */
    finder_overlay_target_t lone = tgt("Lone", 300.0f, 300.0f, 0, 3.0f);
    v.zoom = 2.0f; v.pan_x = 0.0f; v.pan_y = 0.0f;
    CHECK(finder_overlay_layout(&v, &lone, 1, 1, out, FINDER_OVERLAY_MAX_TARGETS) == 0);
    v.pan_x = 300.0f;
    CHECK(finder_overlay_layout(&v, &lone, 1, 1, out, FINDER_OVERLAY_MAX_TARGETS) == 1);

    if (failures == 0) {
        printf("finder_overlay: all checks passed\n");
        return 0;
    }
    printf("finder_overlay: %d failure(s)\n", failures);
    return 1;
}
