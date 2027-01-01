#include "finder_overlay.h"

#include <math.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>

static bool rects_overlap(float ax, float ay, float aw, float ah,
                          float bx, float by, float bw, float bh, float pad)
{
    return ax < bx + bw + pad && ax + aw + pad > bx &&
           ay < by + bh + pad && ay + ah + pad > by;
}

int finder_overlay_max_for_density(uint8_t density)
{
    if (density == 0u) {
        return 3;                       /* Minimal */
    }
    if (density == 1u) {
        return 8;                       /* Normal (default) */
    }
    return FINDER_OVERLAY_MAX_TARGETS;  /* Explore */
}

int finder_overlay_layout(const finder_view_t *view,
                          const finder_overlay_target_t *targets, int target_count,
                          uint8_t density, finder_overlay_placement_t *out,
                          int out_cap)
{
    return finder_overlay_layout_avoiding(view, targets, target_count, density,
                                          NULL, 0, out, out_cap);
}

int finder_overlay_layout_avoiding(const finder_view_t *view,
                                   const finder_overlay_target_t *targets,
                                   int target_count, uint8_t density,
                                   const finder_overlay_rect_t *keepouts,
                                   int keepout_count,
                                   finder_overlay_placement_t *out,
                                   int out_cap)
{
    if (out == NULL || out_cap <= 0) {
        return 0;
    }
    finder_transform_t tr;
    finder_coords_compute(view, &tr);
    if (!tr.valid || targets == NULL || target_count <= 0) {
        return 0;
    }
    if (target_count > FINDER_OVERLAY_MAX_TARGETS) {
        target_count = FINDER_OVERLAY_MAX_TARGETS;
    }
    if (out_cap > FINDER_OVERLAY_MAX_TARGETS) {
        out_cap = FINDER_OVERLAY_MAX_TARGETS;
    }
    int limit = finder_overlay_max_for_density(density);
    if (limit > out_cap) limit = out_cap;

    float axis_x = 0.0f, axis_y = 0.0f;
    finder_coords_optical_axis(view, &axis_x, &axis_y);

    typedef struct {
        int index;
        float sx, sy;
        float dist2;
        uint8_t rank;
        float mag;
    } cand_t;
    cand_t cands[FINDER_OVERLAY_MAX_TARGETS];
    int n = 0;
    for (int i = 0; i < target_count; i++) {
        const finder_overlay_target_t *t = &targets[i];
        if (!t->valid) {
            continue;
        }
        float sx = 0.0f, sy = 0.0f;
        if (!finder_coords_frame_to_screen(view, &tr, t->frame_x, t->frame_y, &sx, &sy)) {
            continue;
        }
        /* Screen-outside targets are never drawn or counted. */
        if (sx < view->view_x || sx >= view->view_x + view->view_w ||
            sy < view->view_y || sy >= view->view_y + view->view_h) {
            continue;
        }
        float dx = t->frame_x - axis_x;
        float dy = t->frame_y - axis_y;
        cands[n].index = i;
        cands[n].sx = sx;
        cands[n].sy = sy;
        cands[n].dist2 = dx * dx + dy * dy;
        cands[n].rank = t->priority_rank;
        cands[n].mag = t->mag;
        n++;
    }
    /* Stable insertion sort: category rank, distance to optical axis,
     * magnitude, original order. */
    for (int i = 1; i < n; i++) {
        cand_t key = cands[i];
        int j = i - 1;
        while (j >= 0) {
            const cand_t *c = &cands[j];
            bool after = (c->rank > key.rank) ||
                         (c->rank == key.rank && c->dist2 > key.dist2) ||
                         (c->rank == key.rank && c->dist2 == key.dist2 &&
                          c->mag > key.mag) ||
                         (c->rank == key.rank && c->dist2 == key.dist2 &&
                          c->mag == key.mag && c->index > key.index);
            if (!after) {
                break;
            }
            cands[j + 1] = cands[j];
            j--;
        }
        cands[j + 1] = key;
    }
    if (n > limit) {
        n = limit;
    }

    float marker_r = FINDER_OVERLAY_MARKER_SIZE * 0.5f;
    for (int i = 0; i < n; i++) {
        const finder_overlay_target_t *t = &targets[cands[i].index];
        finder_overlay_placement_t *p = &out[i];
        memset(p, 0, sizeof(*p));
        snprintf(p->name, sizeof(p->name), "%s", t->name);
        p->screen_x = cands[i].sx;
        p->screen_y = cands[i].sy;
        p->priority_rank = cands[i].rank;
        p->show_marker = true;
        p->show_label = false;
        p->source_index = cands[i].index;
        p->label_h = (float)FINDER_OVERLAY_LABEL_H;
        size_t len = strlen(p->name);
        p->label_w = (float)(len * FINDER_OVERLAY_LABEL_CHAR_W + 4);
    }

    /* Label placement in priority order.  Try the four sides around the
     * marker; reject a candidate that leaves the viewport, covers any
     * selected target centre, or overlaps an already accepted label. */
    for (int i = 0; i < n; i++) {
        finder_overlay_placement_t *p = &out[i];
        float offset = marker_r + (float)FINDER_OVERLAY_LABEL_GAP;
        float cand[4][2];
        cand[0][0] = p->screen_x + offset;                      /* right */
        cand[0][1] = p->screen_y - p->label_h * 0.5f;
        cand[1][0] = p->screen_x - offset - p->label_w;         /* left */
        cand[1][1] = p->screen_y - p->label_h * 0.5f;
        cand[2][0] = p->screen_x - p->label_w * 0.5f;           /* above */
        cand[2][1] = p->screen_y - offset - p->label_h;
        cand[3][0] = p->screen_x - p->label_w * 0.5f;           /* below */
        cand[3][1] = p->screen_y + offset;
        for (int cidx = 0; cidx < 4; cidx++) {
            float lx = cand[cidx][0];
            float ly = cand[cidx][1];
            if (lx < view->view_x + 2.0f ||
                lx + p->label_w > view->view_x + view->view_w - 2.0f ||
                ly < view->view_y + 2.0f ||
                ly + p->label_h > view->view_y + view->view_h - 2.0f) {
                continue;
            }
            bool blocked = false;
            /* A label must never cover any selected target centre (including
             * its own marker's centre region). */
            for (int k = 0; k < n && !blocked; k++) {
                float mx = out[k].screen_x, my = out[k].screen_y;
                if (mx >= lx - marker_r && mx <= lx + p->label_w + marker_r &&
                    my >= ly - marker_r && my <= ly + p->label_h + marker_r) {
                    blocked = true;
                }
            }
            /* Avoid the locked target's higher-priority bracket/label. */
            for (int k = 0; k < keepout_count && !blocked; k++) {
                if (keepouts[k].w <= 0.0f || keepouts[k].h <= 0.0f) {
                    continue;
                }
                if (rects_overlap(lx, ly, p->label_w, p->label_h,
                                  keepouts[k].x, keepouts[k].y,
                                  keepouts[k].w, keepouts[k].h,
                                  (float)FINDER_OVERLAY_LABEL_GAP)) {
                    blocked = true;
                }
            }
            /* Avoid overlap with already accepted, higher-priority labels. */
            for (int k = 0; k < i && !blocked; k++) {
                if (!out[k].show_label) {
                    continue;
                }
                if (rects_overlap(lx, ly, p->label_w, p->label_h,
                                  out[k].label_x, out[k].label_y,
                                  out[k].label_w, out[k].label_h,
                                  (float)FINDER_OVERLAY_LABEL_GAP)) {
                    blocked = true;
                }
            }
            if (!blocked) {
                p->label_x = lx;
                p->label_y = ly;
                p->show_label = true;
                break;
            }
        }
    }
    return n;
}
