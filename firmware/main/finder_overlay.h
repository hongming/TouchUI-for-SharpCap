/* Smart overlay selection and label layout (Phase 04, pure C).
 *
 * Input targets use camera frame pixels (stage 2 of finder_coords); the
 * module maps them through the unified transform, drops off-screen targets,
 * applies density caps (Minimal 3 / Normal 8 / Explore 32), sorts by
 * category priority (Messier, other deep-sky, bright star) then distance to
 * the optical axis, and lays out labels without overlaps or covering target
 * centres.  Higher-zoom screen separation naturally lets more labels fit.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "finder_coords.h"

#define FINDER_OVERLAY_MAX_TARGETS 32
#define FINDER_OVERLAY_MARKER_SIZE 14
#define FINDER_OVERLAY_NAME_MAX    28
#define FINDER_OVERLAY_LABEL_CHAR_W 8
#define FINDER_OVERLAY_LABEL_H     16
#define FINDER_OVERLAY_LABEL_GAP   4

typedef struct {
    char name[FINDER_OVERLAY_NAME_MAX];
    float frame_x, frame_y;   /* camera frame pixels */
    float mag;
    uint8_t priority_rank;    /* 0 Messier, 1 deep-sky, 2 star, 3 other */
    bool valid;
} finder_overlay_target_t;

typedef struct {
    char name[FINDER_OVERLAY_NAME_MAX];
    float screen_x, screen_y; /* marker centre in screen coordinates */
    float label_x, label_y;
    float label_w, label_h;
    bool show_marker;
    bool show_label;
    uint8_t priority_rank;
    int source_index;         /* index into the input targets[] array */
} finder_overlay_placement_t;

/* Screen-coordinate rectangle a normal overlay label must avoid (Phase 08
 * locked-target label/bracket keepout). */
typedef struct {
    float x, y, w, h;
} finder_overlay_rect_t;

int finder_overlay_max_for_density(uint8_t density);

/* Returns number of placements written (<= out_cap and <= density cap). */
int finder_overlay_layout(const finder_view_t *view,
                          const finder_overlay_target_t *targets, int target_count,
                          uint8_t density, finder_overlay_placement_t *out,
                          int out_cap);

/* Same as finder_overlay_layout plus a list of high-priority rectangles
 * (e.g. locked target bracket/label) that ordinary labels must not overlap. */
int finder_overlay_layout_avoiding(const finder_view_t *view,
                                   const finder_overlay_target_t *targets,
                                   int target_count, uint8_t density,
                                   const finder_overlay_rect_t *keepouts,
                                   int keepout_count,
                                   finder_overlay_placement_t *out,
                                   int out_cap);
