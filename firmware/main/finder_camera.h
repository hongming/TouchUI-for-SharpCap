/* TouchUI Finder — ESP32 camera list, selection state and last-used identity
 * (V0.4 Phase 12B, pure C, host-testable).
 *
 * SharpCap owns the camera list and the actual open/selection.  This module
 * only keeps a bounded copy of SharpCap's own ordered list (original index +
 * exact device_name + optional non-sensitive device_id), a per-device
 * last-used preference and the explicit selection state machine.  It never
 * opens a driver, auto-selects a camera, or sends any command itself.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define FINDER_CAMERA_MAX             32
#define FINDER_CAMERA_NAME_MAX        128
#define FINDER_CAMERA_ID_MAX          24
#define FINDER_CAMERA_PAGE_SIZE       4
#define FINDER_CAMERA_NOTE_MAX        80
#define FINDER_CAMERA_PREF_BLOB_SIZE  168u
#define FINDER_CAMERA_PREF_VERSION    1u

typedef enum {
    FINDER_CAM_PHASE_NO_CAMERA = 0,
    FINDER_CAM_PHASE_LIST_LOADING,
    FINDER_CAM_PHASE_LIST_READY,
    FINDER_CAM_PHASE_OPEN_CONFIRM,
    FINDER_CAM_PHASE_OPEN_PENDING,
    FINDER_CAM_PHASE_OPEN_UNCONFIRMED,
    FINDER_CAM_PHASE_CAMERA_SELECTED,
    FINDER_CAM_PHASE_WAITING_FOR_FRAME,
    FINDER_CAM_PHASE_READY,
    FINDER_CAM_PHASE_ERROR,
} finder_camera_phase_t;

typedef enum {
    FINDER_MOUNT_UNKNOWN = 0,
    FINDER_MOUNT_CHECKING,
    FINDER_MOUNT_CONNECTED,
    FINDER_MOUNT_NOT_CONNECTED,
    FINDER_MOUNT_UNAVAILABLE,
} finder_mount_state_t;

typedef struct {
    int index;                         /* SharpCap original list index */
    char device_name[FINDER_CAMERA_NAME_MAX];
    char device_id[FINDER_CAMERA_ID_MAX]; /* opaque non-sensitive token */
    bool has_id;
    bool selected;
} finder_camera_entry_t;

typedef struct {
    bool valid;
    bool has_id;
    char device_id[FINDER_CAMERA_ID_MAX];
    char device_name[FINDER_CAMERA_NAME_MAX];
} finder_camera_pref_t;

typedef struct {
    finder_camera_phase_t phase;
    bool list_loaded;
    bool list_available;
    bool list_loading;
    bool list_truncated;
    uint32_t list_req_seq;
    uint32_t list_generation;
    int count;
    int total_count;
    finder_camera_entry_t entries[FINDER_CAMERA_MAX];
    bool selected_known;
    int selected_index;
    char selected_name[FINDER_CAMERA_NAME_MAX];
    bool selected_has_id;
    char selected_device_id[FINDER_CAMERA_ID_MAX];
    char list_error[FINDER_CAMERA_NOTE_MAX];
    finder_camera_pref_t pref;
    /* Explicit user-confirmed selection target. */
    bool target_valid;
    int target_entry_pos;
    int target_index;
    uint32_t target_list_generation;
    char target_name[FINDER_CAMERA_NAME_MAX];
    char target_id[FINDER_CAMERA_ID_MAX];
    bool target_has_id;
    uint32_t open_seq;
    char note[FINDER_CAMERA_NOTE_MAX];
} finder_camera_model_t;

void finder_camera_init(finder_camera_model_t *m);

/* ---- last-used preference blob (NVS payload; separate from USB secrets) --- */
void finder_camera_pref_defaults(finder_camera_pref_t *p);
bool finder_camera_pref_sanitize(finder_camera_pref_t *p);
bool finder_camera_pref_equal(const finder_camera_pref_t *a,
                              const finder_camera_pref_t *b);
size_t finder_camera_pref_pack(const finder_camera_pref_t *p, uint8_t *out,
                               size_t cap);
bool finder_camera_pref_unpack(const uint8_t *blob, size_t len,
                               finder_camera_pref_t *out);
void finder_camera_set_pref(finder_camera_model_t *m,
                            const finder_camera_pref_t *p);

/* ---- camera list (preserves SharpCap original indices) ------------------- */
void finder_camera_list_begin(finder_camera_model_t *m, uint32_t req_seq);
bool finder_camera_list_apply(finder_camera_model_t *m, uint32_t req_seq,
                              int count, const finder_camera_entry_t *entries,
                              const char *selected_name);
bool finder_camera_list_fail(finder_camera_model_t *m, uint32_t req_seq,
                             const char *error);

/* Last-used entry position in entries[] (-1 when absent or ambiguous).
 * A stored device_id is required to match when present; otherwise an exact
 * device_name is only accepted when it is unique in the current list. */
int finder_camera_last_used_entry(const finder_camera_model_t *m);
int finder_camera_display_entry(const finder_camera_model_t *m, int display_pos);
int finder_camera_display_pos(const finder_camera_model_t *m, int entry_pos);

/* ---- explicit selection flow --------------------------------------------- */
bool finder_camera_begin_confirm(finder_camera_model_t *m, int entry_pos);
void finder_camera_cancel_confirm(finder_camera_model_t *m);
bool finder_camera_confirm_open(finder_camera_model_t *m, uint32_t *seq_out);
bool finder_camera_prepare_retry(finder_camera_model_t *m, uint32_t *seq_out);
void finder_camera_note_selected(finder_camera_model_t *m);
void finder_camera_note_unconfirmed(finder_camera_model_t *m, const char *note);
void finder_camera_note_failed(finder_camera_model_t *m, const char *note);
void finder_camera_note_waiting_frame(finder_camera_model_t *m);
void finder_camera_note_ready(finder_camera_model_t *m, const char *name,
                              const char *device_id);
void finder_camera_note_no_camera(finder_camera_model_t *m);
void finder_camera_note_list_loading(finder_camera_model_t *m);
void finder_camera_note_list_ready(finder_camera_model_t *m);
void finder_camera_clear_target(finder_camera_model_t *m);

/* True when a camera.get snapshot confirms the requested target identity
 * and is safe to compare with connected/open readback. */
bool finder_camera_target_identity_matches(const finder_camera_model_t *m,
                                           const char *name,
                                           const char *device_id);
bool finder_camera_target_still_in_list(const finder_camera_model_t *m);
bool finder_camera_pref_from_target(const finder_camera_model_t *m,
                                    finder_camera_pref_t *out);
bool finder_camera_entry_is_selected_current(const finder_camera_model_t *m,
                                             int entry_pos);

/* ---- read-only mount status classification (no commands here) ----------- */
/* connected: 1 confirmed connected, 0 confirmed disconnected, -1 unknown. */
finder_mount_state_t finder_camera_classify_mount(bool response_ok,
                                                  bool selected,
                                                  int connected);
const char *finder_camera_mount_state_text(finder_mount_state_t state);
const char *finder_camera_phase_text(finder_camera_phase_t phase);
