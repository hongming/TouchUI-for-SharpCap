/* Phase 08 target lock display helpers (pure C, host-testable).
 *
 * The PC resolves a stable catalog target identity and computes the true
 * sky great-circle offset between the calibrated Phase 06 optical axis and
 * the target from a trusted FRESH WCS.  This module owns only local display
 * rules: effective status after solve/USB validity checks, fixed angular
 * ring classification using the Phase 07R ring definitions (ring diameters
 * are diameters, so radius_arcmin = diameter_deg * 30), ASCII/UTF-8 distance
 * formatting, compact summary/detail strings, target hit-testing and label
 * placement.  Display rotation/mirror/zoom/pan never change the offset.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* UI deadband around a ring boundary.  This is a presentation tolerance to
 * avoid toggling "Within/Near" between frames because of tiny numeric or
 * calibration/solve fluctuations; it is NOT a claim about real measurement
 * accuracy.  Centralized here (0.5 arcmin = 30 arcsec) and used by both the
 * "Near X ring" state and host tests. */
#define FINDER_LOCK_RING_TOLERANCE_ARCMIN 0.5f
/* "Near center" wording below 1 arcmin; never claim "Centered" without a
 * verified calibration/solve error model. */
#define FINDER_LOCK_NEAR_CENTER_ARCMIN 1.0f

#define FINDER_LOCK_ID_MAX       24
#define FINDER_LOCK_NAME_MAX     40
#define FINDER_LOCK_TYPE_MAX     24
#define FINDER_LOCK_REASON_MAX   40
#define FINDER_LOCK_STATUS_MAX   24
#define FINDER_LOCK_SOLUTION_MAX 44

#define FINDER_LOCK_TOUCH_RADIUS_PX 24.0f
#define FINDER_LOCK_LABEL_HIT_PAD_PX 4
#define FINDER_LOCK_BRACKET_HALF_PX 22
#define FINDER_LOCK_BRACKET_ARM_PX  8
#define FINDER_LOCK_LABEL_GAP_PX    4
#define FINDER_LOCK_CANDIDATES_MAX  4

typedef enum {
    FINDER_LOCK_STATUS_OFFSET = 0,
    FINDER_LOCK_STATUS_NEAR_CENTER,
    FINDER_LOCK_STATUS_UNCALIBRATED,
    FINDER_LOCK_STATUS_SOLVE_REQUIRED,
    FINDER_LOCK_STATUS_POSITION_UNCERTAIN,
} finder_lock_status_t;

typedef enum {
    FINDER_LOCK_RING_NONE = 0,
    FINDER_LOCK_RING_WITHIN,
    FINDER_LOCK_RING_NEAR,
    FINDER_LOCK_RING_OUTSIDE,
} finder_lock_ring_state_t;

typedef struct {
    float marker_x, marker_y;    /* screen coordinates */
    float label_x, label_y, label_w, label_h;
    bool has_marker, has_label;
} finder_lock_hit_target_t;

/* Strict geometric ring containment: returns the smallest active ring index
 * whose radius (arcmin) contains offset, -1 outside all rings, or -2 when
 * no rings are active / offset invalid. */
int finder_lock_ring_strict(uint8_t reticle_mode, float offset_arcmin);

/* UI classification: WITHIN / NEAR / OUTSIDE using the active ring set and
 * FINDER_LOCK_RING_TOLERANCE_ARCMIN.  *out_index is the matching ring index
 * (0..2) for WITHIN/NEAR, or -1 for OUTSIDE/NONE. */
finder_lock_ring_state_t finder_lock_ring_classify(uint8_t reticle_mode,
                                                   float offset_arcmin,
                                                   int *out_index);

/* Effective display state after local USB/solve/profile/solution checks. */
finder_lock_status_t finder_lock_effective(bool paired,
                                           const char *validity_state,
                                           bool solution_match,
                                           bool profile_match,
                                           bool host_position_valid,
                                           bool host_have_offset,
                                           const char *host_status,
                                           float offset_arcmin);

const char *finder_lock_status_text(finder_lock_status_t status);

/* "Offset <1′" / "Offset 8.6′" / "Offset 1.24°"; empty when invalid. */
void finder_lock_format_offset(float offset_arcmin, char *buf, size_t n);

/* "Within 0.5° ring" / "Near 0.5° ring" / "Outside 4° ring"; empty when the
 * current reticle mode has no rings or offset is unavailable. */
void finder_lock_format_ring(uint8_t reticle_mode, float offset_arcmin,
                             char *buf, size_t n);

/* Compact locked-target summary shown in the one-line target chip. */
void finder_lock_format_summary(const char *id, finder_lock_status_t status,
                                float offset_arcmin, uint8_t reticle_mode,
                                bool in_frame, char *buf, size_t n);

/* Secondary display name: strip a leading "<id> / " prefix (e.g. catalog
 * "M82 / Cigar Galaxy" with id "M82" -> "Cigar Galaxy"); empty when the full
 * name adds nothing beyond the identifier. */
void finder_lock_secondary_name(const char *id, const char *full_name,
                                char *buf, size_t n);

/* Place a target name label near the corner-bracket marker without covering
 * the bracket centre; returns false when no side fits inside the visible
 * image rectangle and viewport. */
bool finder_lock_label_box(int target_x, int target_y,
                           int label_w, int label_h,
                           int img_x0, int img_y0, int img_x1, int img_y1,
                           int view_w, int view_h,
                           int *out_x, int *out_y);

/* Target touch selection: explicit label hits first (padded), else marker
 * hits within touch_radius sorted by distance to the touch point.  Returns
 * candidate count written (0..cap); >1 means ambiguous, open candidate list. */
int finder_lock_hit_test(const finder_lock_hit_target_t *items, int count,
                         float x, float y, float touch_radius,
                         int *out_indices, int out_cap);
