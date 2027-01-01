/* TouchUI for SharpCap — ESP32-P4 USB touch display (viewer UI).
 *
 * Status bar, live preview with touch zoom/pan, exposure/gain presets,
 * one-tap plate solve and sky annotation overlay drawn on the preview.
 * All data comes from the TouchUI relay over the USB link; the device never
 * moves the mount or changes Tracking.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <stdarg.h>
#include <math.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/idf_additions.h"
#include "freertos/semphr.h"
#include "freertos/queue.h"
#include "esp_log.h"
#include "esp_err.h"
#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "lvgl.h"
#include "bsp/esp-bsp.h"
#include "bsp/display.h"
#include "tinyusb.h"
#include "tinyusb_cdc_acm.h"
#include "tinyusb_default_config.h"
#include "usb_link.h"
#include "esp_jpeg_dec.h"
#include "cJSON.h"
#include "finder_config.h"
#if FINDER_JPEG_HW_DECODE_ENABLED
#include "driver/jpeg_decode.h"
#include "finder_jpeg_layout.h"
#endif
#include "app_log.h"
#include "finder_prefs.h"
#include "finder_red_preview.h"
#include "finder_tap.h"
#include "finder_coords.h"
#include "finder_overlay.h"
#include "finder_freshness.h"
#include "finder_calibration.h"
#include "finder_orientation.h"
#include "finder_image_transform.h"
#include "finder_validity.h"
#include "finder_poll_policy.h"
#include "finder_preview_policy.h"
#include "finder_fov.h"
#include "finder_reticle.h"
#include "finder_gain.h"
#include "finder_perf.h"
#include "finder_lock.h"
#include "finder_diag.h"
#include "finder_camera.h"
#include "finder_camera_store.h"
#include "finder_health.h"
#if FINDER_SIM_STOP_ENABLED
#include "finder_obs.h"
#endif
#if FINDER_SIM_STOP_ENABLED
#include "finder_sync_ui.h"
#endif
#include "esp_system.h"
#include "esp_random.h"

typedef struct {
    char id[FINDER_LOCK_ID_MAX];
    char name[FINDER_OVERLAY_NAME_MAX];
    char type[FINDER_LOCK_TYPE_MAX];
    float x, y;
    float mag;
    bool has_mag;
    uint8_t priority_rank;
    bool inside;
    bool show;
} target_t;

#define FINDER_LOCK_MAG_UNKNOWN (-99.0f)

/* Phase 08 session-only target lock.  Identity fields stay valid across
 * overlay/reticle/display changes, USB reconnects and re-solves; position
 * fields are only trusted while solution/profile/frame context matches. */
typedef struct {
    bool active;
    char id[FINDER_LOCK_ID_MAX];
    char name[FINDER_LOCK_NAME_MAX];
    char type[FINDER_LOCK_TYPE_MAX];
    float mag;
    uint32_t seq;
    bool resolving;
    bool have_response;
    uint32_t response_seq;
    char target_id[FINDER_LOCK_ID_MAX];
    char target_name[FINDER_LOCK_NAME_MAX];
    char object_type[FINDER_LOCK_TYPE_MAX];
    float magnitude;
    bool have_magnitude;
    char solution_id[FINDER_LOCK_SOLUTION_MAX];
    char profile_id[FINDER_OPTICS_ID_MAX];
    char calibration_status[24];
    char geometry_key[FINDER_OPTICS_GEOM_KEY_MAX];
    float axis_x, axis_y;
    bool axis_valid;
    int frame_w, frame_h;
    bool host_position_valid;
    bool host_have_offset;
    float offset_arcmin;
    float offset_deg;
    char host_status[FINDER_LOCK_STATUS_MAX];
    bool target_pixel_valid;
    float target_px, target_py;
    bool in_frame;
    char uncertainty_reason[FINDER_LOCK_REASON_MAX];
} target_lock_t;

/* Host solve-validity states (bridge/solve_validity.py). */
enum {
    SOLVE_VAL_NO_SOLUTION = 0,
    SOLVE_VAL_FRESH,
    SOLVE_VAL_STALE,
    SOLVE_VAL_UNKNOWN,
    SOLVE_VAL_SOLVING,
    SOLVE_VAL_FAILED,
};

/* Phase 07R angular-reticle scale (separate from sky-position validity). */
enum {
    ANG_SCALE_UNKNOWN = 0,
    ANG_SCALE_SOLVED,
    ANG_SCALE_CACHED,
    ANG_SCALE_ESTIMATED,
};

typedef struct {
    bool parsed;
    bool available;
    uint8_t state;
    bool estimated;
    bool cached;
    float pixel_scale_arcsec;
    char reason[48];
    char profile_id[FINDER_OPTICS_ID_MAX];
    char geometry_key[FINDER_OPTICS_GEOM_KEY_MAX];
    int frame_w, frame_h;
    uint32_t generation;
} angular_scale_t;

/* Phase 06 optics profile / alignment status (host-authoritative config). */
typedef struct {
    char id[FINDER_OPTICS_ID_MAX];
    char name[FINDER_OPTICS_NAME_MAX];
    bool calibrated;                 /* stored calibration exists */
    char state[24];                  /* calibrated/uncalibrated/confirmation_required/recalibration_required/unavailable */
    char reason[FINDER_OPTICS_REASON_MAX];
    char message[FINDER_OPTICS_MESSAGE_MAX];
    bool active_point_valid;         /* resolved point usable only when calibrated */
    float active_x, active_y;
    bool stored_point_valid;
    float stored_x, stored_y;
    char calibrated_at[32];
    char camera[FINDER_OPTICS_CAMERA_MAX];
    int image_w, image_h;
    int roi_x, roi_y, roi_w, roi_h;
    int full_w, full_h;
    char capture_area[64];
    char binning[FINDER_OPTICS_CELL_MAX];
    char geometry_key[FINDER_OPTICS_GEOM_KEY_MAX];
    char coord_sys[FINDER_OPTICS_COORD_MAX];
    int coord_version;
} optics_profile_t;

typedef struct {
    bool parsed;
    bool have_current_geometry;
    int count;
    int active_index;
    char active_id[FINDER_OPTICS_ID_MAX];
    char active_name[FINDER_OPTICS_NAME_MAX];
    char active_state[24];
    char active_reason[FINDER_OPTICS_REASON_MAX];
    char active_message[FINDER_OPTICS_MESSAGE_MAX];
    bool active_point_valid;
    float active_x, active_y;
    int current_w, current_h;
    int roi_x, roi_y, roi_w, roi_h;
    int full_w, full_h;
    char capture_area[64];
    char binning[FINDER_OPTICS_CELL_MAX];
    char geometry_key[FINDER_OPTICS_GEOM_KEY_MAX];
    char camera[FINDER_OPTICS_CAMERA_MAX];
    char coord_sys[FINDER_OPTICS_COORD_MAX];
    int coord_version;
    uint32_t generation;
    char error[64];
    uint32_t done_seq;
    int done_op;
    bool done_ok;
    char done_message[FINDER_OPTICS_MESSAGE_MAX];
} optics_status_t;

enum { OPTICS_OP_NONE = 0, OPTICS_OP_SAVE, OPTICS_OP_RESET, OPTICS_OP_SELECT };

typedef struct {
    bool inflight;
    int op;
    uint32_t seq;
    char profile_id[FINDER_OPTICS_ID_MAX];
    float x, y;
    char geometry_key[FINDER_OPTICS_GEOM_KEY_MAX];
} optics_request_t;

typedef struct {
    bool paired;
    bool camera_ok;
    float exp_value;
    float exp_vals[MAX_PRESETS];
    int exp_n;
    bool exp_avail;
    float gain_value;
    float gain_vals[MAX_GAIN_PRESETS];
    int gain_n;
    bool gain_avail;
    bool gain_range_known;
    float gain_min;
    float gain_max;
    char solve_text[64];
    int64_t solve_done_ms;
    bool solving;
    char message[96];
    bool overlay_enabled;
    bool overlay_valid;
    float mag_limit;
    int cam_w, cam_h;
    target_t targets[MAX_TARGETS];
    int target_n;
    int img_w, img_h;                 /* oriented displayed buffer dimensions */
    int src_img_w, src_img_h;         /* decoded source image dimensions */
    uint8_t img_rot;                  /* display transform used for img buffer */
    bool img_flip_h;
    bool img_flip_v;
    bool preview_active;
    /* Phase 11 device-side evidence for System Status. */
    bool camera_poll_ok;
    int64_t camera_updated_ms;
    char camera_name[64];
    char adapter_build[48];
    uint8_t camera_device_state;      /* finder_diag_camera_dev_t */
    /* Phase 12B: exact actual camera identity + read-only mount evidence. */
    char camera_actual_name[FINDER_CAMERA_NAME_MAX];
    char camera_device_id[FINDER_CAMERA_ID_MAX];
    bool camera_actual_known;
    bool mount_poll_ok;
    int64_t mount_updated_ms;
    uint8_t mount_state;              /* finder_mount_state_t */
    /* Phase 04 solve validity (from annotation.identify.status / sky targets). */
    bool validity_seen;
    uint8_t solution_state;
    char solution_reason[40];
    char solution_solved_at[32];
    char solution_id[44];
    float solution_age_s;
    int64_t solution_age_anchor_ms;
    bool solution_age_known;
    int64_t validity_last_host_ok_ms; /* R12: last successful host validity */
    bool validity_requires_resolve;   /* R12: link-loss requires new solve */
    char validity_rejected_id[44];    /* old solution id not reused after loss */
    bool field_motion_verified;
    /* Phase 06 active optics profile + calibration resolution summary. */
    optics_status_t optics;
    /* Phase 07R fixed angular reticle scale. */
    angular_scale_t angular_scale;
    /* Phase 08 session-only target lock + last read-only resolve result. */
    target_lock_t lock;
    /* Phase 09 Solve Assist mirror (host transaction is authoritative). */
    bool assist_active;
    bool assist_have_job;
    char assist_job_id[48];
    char assist_state[24];
    char assist_outcome[64];
    char assist_message[64];
    char assist_error_code[40];
    char assist_error_message[96];
    bool assist_cancelling;
    bool assist_solve_success;
    bool assist_restore_unconfirmed;
    bool assist_ready;
    bool assist_have_current;
    bool assist_presets_seen;
    bool assist_have_selected;
    char assist_unavailable[72];
    uint16_t assist_current_ms;
    uint16_t assist_original_ms;
    uint16_t assist_applied_ms;
    uint16_t assist_preset_ms;
    uint16_t assist_presets_mask;
} app_state_t;

typedef struct {
    uint8_t kind;
    uint8_t index;
    uint16_t gen;
#if FINDER_PERF_DIAG_ENABLED
    int64_t queued_us;
#endif
} ui_cmd_t;

enum { CMD_SET_EXP = 1, CMD_SET_GAIN, CMD_SOLVE, CMD_OVERLAY_TOGGLE, CMD_MAG_DOWN, CMD_MAG_UP,
       CMD_OPTICS_REFRESH, CMD_OPTICS_OP, CMD_SOLVE_ASSIST_OPEN,
       CMD_SOLVE_ASSIST_START, CMD_SOLVE_ASSIST_CANCEL,
       CMD_CAMERA_LIST, CMD_CAMERA_CONFIRM, CMD_CAMERA_RETRY, CMD_CAMERA_ABORT
#if FINDER_SIM_STOP_ENABLED
       , CMD_SYNC_START, CMD_SYNC_CONFIRM, CMD_SYNC_CANCEL
#endif
};

static app_state_t s_state;
static optics_profile_t s_optics_profiles[FINDER_OPTICS_MAX_PROFILES];
static optics_request_t s_optics_req;
/* Phase 14R1: tiny critical sync/queue storage is static so it cannot fail
 * allocation and leave UI/worker tasks without a lock or frame signal. */
static StaticSemaphore_t s_state_lock_storage;
static StaticSemaphore_t s_frame_sem_storage;
static StaticQueue_t s_cmd_queue_storage;
static uint8_t s_cmd_queue_items[8 * sizeof(ui_cmd_t)]
    __attribute__((aligned(portBYTE_ALIGNMENT)));
static SemaphoreHandle_t s_state_lock;
static QueueHandle_t s_cmd_queue;
static SemaphoreHandle_t s_frame_sem;

/* Phase 14R1: each existing response owner gets its own preallocated PSRAM
 * slot.  Keeping 17 distinct buffers preserves nested/overlapping callers
 * (for example handle_command -> optics_handle_request -> refresh_*). */
enum {
    RESP_SLOT_REFRESH_CAMERA = 0,
    RESP_SLOT_MOUNT_STATUS,
    RESP_SLOT_CAMERA_LIST,
    RESP_SLOT_CAMERA_OPEN,
    RESP_SLOT_SOLVE_STATUS,
    RESP_SLOT_VALIDITY,
    RESP_SLOT_OVERLAY,
    RESP_SLOT_OPTICS_PROFILES,
    RESP_SLOT_ANGULAR_SCALE,
    RESP_SLOT_DIAGNOSTICS,
    RESP_SLOT_TARGET_LOCK,
    RESP_SLOT_ASSIST_STATUS,
    RESP_SLOT_ASSIST_START,
    RESP_SLOT_ASSIST_CANCEL,
    RESP_SLOT_OPTICS_OP,
    RESP_SLOT_COMMAND,
    RESP_SLOT_PREVIEW,
    RESP_SLOT_COUNT
};
_Static_assert(RESP_SLOT_COUNT == LINK_RESPONSE_SLOTS,
               "response slot table must match usb_link pool");
static uint8_t *s_jpeg_buf;
static volatile size_t s_jpeg_len;
/* Set while a user command is queued or executing so preview yields the
 * USB request lock and SharpCap's dispatcher to the command. */
static volatile bool s_ui_pending = false;
/* Phase 12B: camera-switch preview hold.  While true preview_task stops only
 * its own owned session, confirms it ended and pauses; g_preview_hold_ack is
 * set only after that confirmation (or when no own session exists), and
 * g_preview_hold_foreign reports another client still owns a session. */
static volatile bool g_preview_hold = false;
static volatile bool g_preview_hold_ack = false;
static volatile bool g_preview_hold_foreign = false;
static volatile bool s_preview_foreign_active = false;
static volatile uint32_t s_preview_frame_seq = 0;
static volatile uint32_t s_camera_wait_baseline = 0;
static finder_camera_model_t s_camera_model;   /* guarded by s_state_lock */
static volatile bool s_camera_list_refresh_now = true;
/* True while an opaque modal (EXP/GAIN panel or Settings) covers the preview.
 * Preview polling pauses so camera.set / UI commands get the USB link at once. */
static volatile bool g_preview_pause = false;
/* Local render invalidation generation: incremented on theme switch, wake,
 * and new preview session so the next frame is requested in full even when
 * the relay would otherwise send a metadata-only duplicate. */
static volatile uint32_t s_preview_force_gen = 1;

/* UI objects */
static lv_obj_t *g_preview;
static lv_obj_t *g_img;
static lv_image_dsc_t g_img_dsc;
static uint8_t *g_img_buf_a;
static uint8_t *g_img_buf_b;
static uint8_t *g_decode_buf; /* decoded source frame scratch (PSRAM) */
static uint8_t *g_displayed_buf = NULL; /* buffer LVGL is currently reading */
static lv_obj_t *g_status_left, *g_status_right;
static lv_obj_t *g_exp_btn, *g_gain_btn, *g_exp_btn_label, *g_gain_btn_label;
static lv_obj_t *g_solve_btn, *g_solve_btn_label, *g_overlay_btn, *g_overlay_btn_label;
static lv_obj_t *g_settings_btn;
static lv_obj_t *g_zoom_in_btn, *g_zoom_out_btn;
typedef struct {
    char id[FINDER_LOCK_ID_MAX];
    char name[FINDER_OVERLAY_NAME_MAX];
    char type[FINDER_LOCK_TYPE_MAX];
    float mag;
    bool have_mag;
    bool locked;
} finder_hit_meta_t;
/* Phase 08 target lock UI objects + modal (session only). */
static lv_obj_t *g_lock_circle;
static lv_obj_t *g_lock_arms[8];
static lv_obj_t *g_lock_label;
static lv_obj_t *g_lock_chip;
static lv_obj_t *g_target_modal, *g_target_panel;
static lv_obj_t *g_target_title, *g_target_body;
static lv_obj_t *g_target_btn_primary, *g_target_btn_secondary, *g_target_btn_close;
static lv_obj_t *g_target_cand_btns[FINDER_LOCK_CANDIDATES_MAX];
static lv_obj_t *g_target_cand_cancel;
static int g_lock_chip_rect_x = 0, g_lock_chip_rect_y = 0;
static int g_lock_chip_rect_w = 0, g_lock_chip_rect_h = 0;
static bool g_lock_chip_rect_visible = false;
typedef enum {
    TARGET_MODAL_NONE = 0,
    TARGET_MODAL_INFO,
    TARGET_MODAL_CANDIDATES,
    TARGET_MODAL_DETAIL,
} target_modal_mode_t;
static target_modal_mode_t g_target_modal_mode = TARGET_MODAL_NONE;
static finder_hit_meta_t g_popup_target;
static finder_hit_meta_t g_target_candidates[FINDER_LOCK_CANDIDATES_MAX];
static int g_target_candidate_n = 0;
static void target_modal_hide_only(void);
static bool target_lock_handle_single_tap(int x, int y);
static void target_lock_chip_cb(lv_event_t *e);
static void build_target_modal(lv_obj_t *scr);
static void refresh_target_modal_ui(void);
/* Phase 09 Solve Assist modal UI objects. */
static lv_obj_t *g_assist_modal, *g_assist_panel;
static lv_obj_t *g_assist_current_label, *g_assist_status_label;
static lv_obj_t *g_assist_note_label, *g_assist_detail_label;
static lv_obj_t *g_assist_preset_btns[FINDER_ASSIST_PRESET_COUNT];
static lv_obj_t *g_assist_btn_start, *g_assist_btn_cancel;
static uint8_t g_assist_selected_idx = 2u;
static bool g_solve_long_fired = false;
static bool s_assist_message_priority = false;
static volatile bool s_boot_init_done = false;
static bool s_assist_poll_now = true;
/* Phase 11: host diagnostics + preview health + System Status page state. */
static uint8_t s_msg_prio = FINDER_MSG_PRIO_NONE;
static finder_diag_host_t s_diag_host;         /* guarded by s_state_lock */
static finder_preview_health_t s_pv_health;    /* guarded by s_state_lock */
static volatile bool s_diag_refresh_now = true;
static volatile bool s_camera_refresh_now = true;
static volatile bool s_sys_open = false;
static volatile uint32_t s_preview_retry_gen = 0;
static bool s_diag_unsupported = false;
static lv_obj_t *g_sys_modal, *g_sys_panel;
static lv_obj_t *g_sys_conn_vals[7];
static lv_obj_t *g_sys_cam_vals[9];
static lv_obj_t *g_sys_dev_vals[5];
static void build_sys_status_modal(lv_obj_t *scr);
static void sys_page_open_cb(lv_event_t *e);
static void build_camera_ui(lv_obj_t *scr);
static void refresh_camera_ui(const app_state_t *snap, bool paired,
                              const finder_diag_report_t *rep);
static void camera_page_open_cb(lv_event_t *e);
static void refresh_sys_status_ui(const app_state_t *snap,
                                  const finder_diag_report_t *rep, bool paused);
static void ui_set_label_cached(lv_obj_t *label, char *cache, size_t cache_cap,
                                const char *text);
static void build_solve_assist_modal(lv_obj_t *scr);
static void refresh_solve_assist_modal_ui(void);
static void solve_assist_open(void);
static void solve_assist_modal_hide_only(void);
static bool solve_assist_modal_visible(void);
static void ret_place(lv_obj_t *obj, int x, int y, int w, int h, bool show);
static lv_obj_t *g_exp_btns[MAX_PRESETS], *g_gain_btns[MAX_GAIN_PRESETS];
static lv_obj_t *g_exp_labels[MAX_PRESETS], *g_gain_labels[MAX_GAIN_PRESETS];
static lv_obj_t *g_mag_label, *g_message_label;
static lv_obj_t *g_dots[MAX_TARGETS], *g_labels[MAX_TARGETS];
static volatile uint16_t s_exp_req_gen = 0, s_gain_req_gen = 0;

static finder_freshness_t s_freshness; /* guarded by s_state_lock */
static volatile uint32_t s_overlay_epoch = 0; /* bumped on solve start */

/* Reticle objects (Phase 04/07R) - children of g_preview. */
static lv_obj_t *g_ret_h1, *g_ret_h2, *g_ret_v1, *g_ret_v2;

/* Phase 03 view/gesture state */
static int g_view_h = PREVIEW_H;
static bool g_immersive = false;
static float g_zoom = 1.0f;
static float g_pan_x = 0.0f, g_pan_y = 0.0f;
static bool g_touch_active = false;
static bool g_preview_touch = false;
static bool g_drag_active = false;
static lv_point_t g_last_touch;
static uint32_t g_press_start_tick = 0;
static lv_point_t g_press_start_point;
static bool g_pinch_active = false;
static uint32_t g_pinch_end_time = 0;
static float g_pinch_base_zoom = 1.0f;
static float g_pinch_base_dist = 1.0f;
static bool g_pinch_to_single = false;
static finder_tap_t g_tap;
#if FINDER_SIM_STOP_ENABLED
static bool preview_viewport_now(int *x0, int *y0, int *x1, int *y1);
#endif
static bool preview_point_allowed(int x, int y);

/* Phase 06 calibration mode (explicitly entered from Settings -> Optical
 * Alignment -> Calibrate; taps only select a software point while active). */
static volatile bool g_calibrating = false;
static bool g_cal_saving = false;
static bool g_cal_geom_changed = false;
static float g_cal_x = 0.0f, g_cal_y = 0.0f;
static float g_cal_frame_w = 0.0f, g_cal_frame_h = 0.0f;
static char g_cal_profile_id[FINDER_OPTICS_ID_MAX];
static char g_cal_profile_name[FINDER_OPTICS_NAME_MAX];
static char g_cal_geometry_key[FINDER_OPTICS_GEOM_KEY_MAX];
static char g_cal_message[FINDER_OPTICS_MESSAGE_MAX];
static char g_align_message[FINDER_OPTICS_MESSAGE_MAX];
static float g_cal_saved_zoom = 1.0f;
static float g_cal_saved_pan_x = 0.0f, g_cal_saved_pan_y = 0.0f;
static uint32_t g_optics_handled_seq = 0;
static bool g_align_reset_armed = false;
static uint32_t g_align_reset_arm_tick = 0;

/* ---- theme system (Phase 02) ------------------------------------------- */
typedef struct {
    uint32_t bg, panel, btn, btn_pressed, btn_active, text, dim;
    uint32_t accent, ok, bad, info, overlay, border, slider_track, slider_knob;
    uint32_t reticle;
    uint32_t ring;   /* low-glare angular ring/label colour */
} theme_palette_t;

/* Night / Deep Night palettes are pure red on black (G = B = 0). */
static const theme_palette_t k_themes[FINDER_PREFS_THEME_MAX + 1] = {
    [FINDER_PREFS_THEME_DAY] = {
        0x0b0d12, 0x161b26, 0x1f2838, 0x18202e, 0x2a6fd6, 0xf2f4f8, 0x8a93a6,
        0xffd166, 0x7ee787, 0xff8a8a, 0x9fd1ff, 0xffd166, 0x3a4558, 0x1f2838, 0x2a6fd6,
        0xffd166, 0xb8a05a,
    },
    [FINDER_PREFS_THEME_DUSK] = {
        0x05070a, 0x0c1017, 0x151b26, 0x0f141d, 0x1d4f9a, 0xb9c0cc, 0x606a7a,
        0xb08a3c, 0x5a9a63, 0xb85f5f, 0x6f93b3, 0xb08a3c, 0x2a323f, 0x1a222e, 0x1d4f9a,
        0xb08a3c, 0x806a3c,
    },
    [FINDER_PREFS_THEME_NIGHT] = {
        0x000000, 0x060000, 0x180000, 0x300000, 0x600000, 0xd00000, 0x700000,
        0xe00000, 0xb00000, 0xff0000, 0xb00000, 0xe00000, 0x500000, 0x200000, 0xe00000,
        0xff0000, 0x800000,
    },
    [FINDER_PREFS_THEME_DEEP_NIGHT] = {
        0x000000, 0x000000, 0x0a0000, 0x180000, 0x300000, 0xa00000, 0x580000,
        0xb00000, 0x900000, 0xc00000, 0x900000, 0xb00000, 0x300000, 0x140000, 0xb00000,
        0xc00000, 0x700000,
    },
};

enum { LBL_TEXT = 0, LBL_DIM, LBL_ACCENT, LBL_INFO, LBL_OK, LBL_BAD };

static uint8_t g_theme = FINDER_PREFS_DEFAULT_THEME;
static uint8_t g_brightness = FINDER_PREFS_DEFAULT_BRIGHTNESS;

static const theme_palette_t *pal(void)
{
    return &k_themes[g_theme <= FINDER_PREFS_THEME_MAX ? g_theme : 0];
}
static lv_obj_t *g_status_bar, *g_dock, *g_modal, *g_modal_panel;
static lv_obj_t *g_bright_minus_btn, *g_bright_plus_btn, *g_bright_label;
static lv_obj_t *g_bright_value_label;
static lv_obj_t *g_theme_btns[FINDER_PREFS_THEME_MAX + 1];
static lv_obj_t *g_reticle_btn;
static lv_obj_t *g_autooff_btns[FINDER_AUTOOFF_OPTION_COUNT];
static lv_obj_t *g_overlay_density_btns[3];
static lv_obj_t *g_overlay_modal, *g_overlay_panel, *g_overlay_summary;
static lv_obj_t *g_alignment_modal, *g_alignment_panel;
static lv_obj_t *g_align_profile_label, *g_align_status_label, *g_align_detail_label;
static lv_obj_t *g_align_message_label, *g_align_calibrate_btn, *g_align_reset_btn;
static lv_obj_t *g_align_prev_btn, *g_align_next_btn;
static lv_obj_t *g_cal_panel, *g_cal_guide_label, *g_cal_info_label;
static lv_obj_t *g_cal_save_btn, *g_cal_cancel_btn, *g_cal_center_btn;
static lv_obj_t *g_cal_arrow_btns[4];
static lv_obj_t *g_cal_ring, *g_cal_dot, *g_cal_h1, *g_cal_h2, *g_cal_v1, *g_cal_v2;
/* Phase 07R: angular reticle rings layer, ring labels, hint, orientation page. */
static lv_obj_t *g_reticle_layer;
static lv_obj_t *g_ring_labels[FINDER_RETICLE_MAX_RINGS];
static lv_obj_t *g_reticle_hint_label;
static lv_obj_t *g_view_modal, *g_view_panel;
static lv_obj_t *g_orient_info_label, *g_orient_scale_label;
static lv_obj_t *g_rot_btns[4], *g_flip_h_btn, *g_flip_v_btn;
static finder_fov_segment_t g_ring_segments[FINDER_RETICLE_MAX_SEGMENTS];
static int g_ring_segment_count = 0;
static bool g_ring_estimated = false;
static char g_reticle_feedback[48];
static uint32_t g_reticle_feedback_until_tick = 0;
static void reticle_layer_draw_cb(lv_event_t *e);
static void refresh_view_modal_ui(void);
static lv_obj_t *g_about_preview_label, *g_about_solve_label;
static lv_obj_t *g_bright_slider;
static lv_obj_t *g_param_modal, *g_param_panel, *g_param_title, *g_param_current;
static uint8_t g_param_kind = 0; /* 0 none, 1 exposure, 2 gain */
static bool g_params_open = false;
static finder_lock_hit_target_t g_hit_targets[MAX_TARGETS + 1];
static finder_hit_meta_t g_hit_meta[MAX_TARGETS + 1];
static int g_hit_count = 0;

/* Phase 12B camera selection / hardware startup UI objects (built once). */
static lv_obj_t *g_cam_pick_panel, *g_cam_pick_sub, *g_cam_pick_note, *g_cam_pick_page;
static lv_obj_t *g_cam_pick_rows[FINDER_CAMERA_PAGE_SIZE];
static lv_obj_t *g_cam_pick_badges[FINDER_CAMERA_PAGE_SIZE];
static lv_obj_t *g_cam_pick_prev, *g_cam_pick_next, *g_cam_pick_refresh;
static lv_obj_t *g_camera_modal, *g_camera_panel;
static lv_obj_t *g_camera_page_current, *g_camera_page_status, *g_camera_page_last, *g_camera_page_note;
static lv_obj_t *g_camera_page_change, *g_camera_page_refresh;
static lv_obj_t *g_camera_picker_modal, *g_camera_picker_panel;
static lv_obj_t *g_camera_picker_sub, *g_camera_picker_page, *g_camera_picker_note;
static lv_obj_t *g_camera_picker_rows[FINDER_CAMERA_PAGE_SIZE];
static lv_obj_t *g_camera_picker_badges[FINDER_CAMERA_PAGE_SIZE];
static lv_obj_t *g_camera_picker_prev, *g_camera_picker_next, *g_camera_picker_refresh;
static lv_obj_t *g_cam_confirm_modal, *g_cam_confirm_panel, *g_cam_confirm_name;
static lv_obj_t *g_cam_confirm_warn, *g_cam_confirm_open, *g_cam_confirm_cancel;
static lv_obj_t *g_startup_modal, *g_startup_panel, *g_startup_title, *g_startup_name;
static lv_obj_t *g_startup_cam_val, *g_startup_mount_val, *g_startup_preview_val;
static lv_obj_t *g_startup_note, *g_startup_retry, *g_startup_close;
static int s_camera_page = 0;
static bool s_startup_ui_visible = false;
static bool s_cam_confirm_change = false;
static volatile bool s_camera_overlay_visible = false;
static lv_obj_t *g_btn_reg[192];
static int g_btn_reg_n = 0;
static lv_obj_t *g_lbl_reg[192];
static uint8_t g_lbl_role[192];
static int g_lbl_reg_n = 0;
static lv_obj_t *g_sleep_overlay;
static bool g_modal_open = false;
static bool g_modal_syncing = false;
static bool g_boot_backlight_pending = false;
static int64_t g_boot_ms = 0;
static volatile bool g_screen_on = true;
#if FINDER_SIM_STOP_ENABLED
static lv_obj_t *g_stop_btn = NULL;
static lv_obj_t *g_stop_sim_label = NULL;
static lv_obj_t *g_stop_title_label = NULL;
static lv_obj_t *g_stop_status_label = NULL;
static finder_stop_touch_state_t g_stop_touch;
static finder_stop_interact_t g_stop_in;      /* one snapshot for all uses */
static finder_stop_view_t g_stop_view;
/* Written only by update_ui (LVGL task / UI timer); read by the SIM-only
 * key-scan task, hence volatile. */
static volatile bool g_stop_view_valid = false;
static finder_stop_touch_result_t g_stop_dr;
static bool g_stop_ui_was_active = false;
#if FINDER_SIM_STOP_ENABLED
static int g_stop_obs_last_state = -1;
static bool g_stop_obs_was_active = false;
/* Phase 15R4A-5 SIM-only obs state (UI task only): the STOP generation the
 * last committed refresh observed (distinguishes a commit of a new
 * generation from a repeated render of the same state), the last rendered
 * availability, and the Sync flow state for transition events. */
static uint32_t g_stop_obs_last_gen = 0;
static bool g_stop_obs_last_available = false;
static bool g_stop_obs_avail_valid = false;
static uint8_t g_sync_obs_last_state = 0xFFu;
#endif
static bool g_stop_button_has_inflight = false;
/* Page generation: bumped on black-wake, page switches, modal open/close
 * and Sleep so press edges from the previous page are never delivered to
 * the new page.  Read/written by update_ui (LVGL task) and the SIM-only
 * key-scan task; volatile so the scan task notices a page change at once. */
static volatile uint32_t s_stop_touch_gen = 0;
static bool g_stop_modal_was_shown[10];
static bool g_stop_apply_pending = false;   /* touch frame plans a page switch */
static volatile bool g_stop_view_hold = false; /* tick mid-flight: view not current */
static int g_stop_layout_hidden_done = -1;  /* chrome hide state last applied */
#define FINDER_CROP_DY (FINDER_STOP_SHIFT_Y - STATUS_H)   /* 32 */
static bool g_stop_layout_pending = false;
static int s_stop_layout_done = -1;
static bool s_stop_scan_created = false;
static bool s_stop_scan_started = false;
static void stop_ui_refresh(void);
static void stop_modal_track(void);
static void stop_scan_tick(void *arg);
static uint32_t stop_interaction_blockers(bool screen_on, bool wake_swallow_now,
                                          bool occluded);
static void stop_ui_layout_request(void);
static void stop_scan_consume(void);
static void stop_page_generation_bump(void);
static bool stop_scan_take_stop_tap(uint32_t page_gen);
static uint32_t stop_scan_take_status_mask(uint32_t page_gen);
static void stop_touch_deliver(int count, const int *xs, const int *ys,
                               bool wake_swallow_now);
static int stop_layout_want_state(void);
static void stop_layout_apply_now(void);
static void stop_ui_modal_top_apply(void);
static void stop_modal_shown(lv_obj_t *modal);
static void stop_invalidate_local_projection(void);
static void stop_layout_hide_page(int state);
static void stop_immersive_toggle_apply(void);

/* Phase 15E SIM-only Solve & Sync UI/workflow state. */
static finder_sync_ctx_t g_sync_ctx;
static lv_obj_t *g_sync_entry_btn = NULL;
static lv_obj_t *g_sync_modal = NULL, *g_sync_panel = NULL;
static lv_obj_t *g_sync_title_label = NULL, *g_sync_body_label = NULL;
static lv_obj_t *g_sync_status_label = NULL;
static lv_obj_t *g_sync_start_btn = NULL, *g_sync_confirm_btn = NULL;
static lv_obj_t *g_sync_cancel_btn = NULL, *g_sync_close_btn = NULL;
static finder_sync_state_t g_sync_last_state = FINDER_SYNC_STATE_IDLE;
static void build_sync_ui(lv_obj_t *scr);
static void sync_ui_refresh(void);
static bool sync_modal_visible(void);
static void sync_ui_invalidate_external(const char *reason);
static void sync_ui_link_lost(void);
static void sync_cmd_start(void);
static void sync_cmd_confirm(void);
static void sync_cmd_cancel(void);
static void sync_after_solve_poll(void);
#endif
static volatile bool g_wake_refresh = false;
static volatile bool g_first_frame_ready = false;
static bool g_sleep_need_release = false;
static bool g_wake_swallow = false;
static uint32_t g_last_activity_tick = 0;
static bool g_lp_candidate = false;
static uint32_t g_lp_start_tick = 0;
static lv_point_t g_lp_point;

/* ---------- state helpers (any task) ---------- */

static void state_set_message_prio(const char *text, uint8_t prio)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    if (finder_msg_should_replace(s_msg_prio, prio)) {
        strncpy(s_state.message, text, sizeof(s_state.message) - 1);
        s_state.message[sizeof(s_state.message) - 1] = '\0';
        s_msg_prio = prio;
    }
    xSemaphoreGive(s_state_lock);
}

/* Clear the current notice only when it is not more important than max_prio
 * (Phase 11 priority order: assist restore > auth > USB > host > camera >
 * preview > operation > info). */
static void state_clear_message_prio(uint8_t max_prio)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    if (finder_msg_should_clear(s_msg_prio, max_prio)) {
        s_state.message[0] = '\0';
        s_msg_prio = FINDER_MSG_PRIO_NONE;
        if (max_prio >= FINDER_MSG_PRIO_ASSIST) {
            s_assist_message_priority = false;
        }
    }
    xSemaphoreGive(s_state_lock);
}

static void state_set_message(const char *text)
{
    if (s_assist_message_priority) {
        return;   /* retain high-priority exposure-unconfirmed notice */
    }
    state_set_message_prio(text, FINDER_MSG_PRIO_OPERATION);
}

static void assist_set_priority_message(const char *text)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    strncpy(s_state.message, text, sizeof(s_state.message) - 1);
    s_state.message[sizeof(s_state.message) - 1] = '\0';
    s_assist_message_priority = true;
    s_msg_prio = FINDER_MSG_PRIO_ASSIST;
    xSemaphoreGive(s_state_lock);
}

/* Clear only the untrusted position/offset fields; locked identity and the
 * UI sequence number survive invalidation, disconnect and re-solve. */
static void lock_clear_position_locked(target_lock_t *lk)
{
    if (lk == NULL) {
        return;
    }
    lk->resolving = false;
    lk->have_response = false;
    lk->response_seq = 0;
    lk->target_id[0] = '\0';
    lk->target_name[0] = '\0';
    lk->object_type[0] = '\0';
    lk->magnitude = 0.0f;
    lk->have_magnitude = false;
    lk->solution_id[0] = '\0';
    lk->profile_id[0] = '\0';
    lk->calibration_status[0] = '\0';
    lk->geometry_key[0] = '\0';
    lk->axis_x = lk->axis_y = 0.0f;
    lk->axis_valid = false;
    lk->frame_w = lk->frame_h = 0;
    lk->host_position_valid = false;
    lk->host_have_offset = false;
    lk->offset_arcmin = 0.0f;
    lk->offset_deg = 0.0f;
    lk->host_status[0] = '\0';
    lk->target_pixel_valid = false;
    lk->target_px = lk->target_py = 0.0f;
    lk->in_frame = false;
    lk->uncertainty_reason[0] = '\0';
}

/* Explicit user Lock / Change target.  RAM/session only, never writes NVS,
 * overlay/reticle prefs or any SharpCap/device state. */
static bool target_lock_set(const char *id, const char *name, const char *type,
                            float mag, bool have_mag)
{
    if (id == NULL || id[0] == '\0') {
        return false;
    }
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    target_lock_t *lk = &s_state.lock;
    lock_clear_position_locked(lk);
    lk->active = true;
    lk->seq++;
    snprintf(lk->id, sizeof(lk->id), "%.*s", (int)(sizeof(lk->id) - 1), id);
    snprintf(lk->name, sizeof(lk->name), "%s",
             (name != NULL && name[0] != '\0') ? name : lk->id);
    snprintf(lk->type, sizeof(lk->type), "%s", type != NULL ? type : "");
    lk->mag = have_mag ? mag : FINDER_LOCK_MAG_UNKNOWN;
    lk->resolving = true;
    xSemaphoreGive(s_state_lock);
    return true;
}

/* Explicit Clear target: hides highlight/offset/status only.  Overlay switch
 * and reticle mode are deliberately untouched. */
static void target_lock_clear(void)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    target_lock_t *lk = &s_state.lock;
    lock_clear_position_locked(lk);
    lk->active = false;
    lk->seq++;
    lk->id[0] = '\0';
    lk->name[0] = '\0';
    lk->type[0] = '\0';
    lk->mag = FINDER_LOCK_MAG_UNKNOWN;
    xSemaphoreGive(s_state_lock);
}

/* Bind a response descriptor to its own preallocated PSRAM buffer.  Failure
 * is permanent for that slot (pool is allocated once at startup) and callers
 * must return safely without dereferencing NULL. */
static bool resp_bind(link_response_t *resp, int slot)
{
    if (resp == NULL) {
        return false;
    }
    /* Phase 15R4A-1: capacity comes from the pool slot geometry through the
     * unified binding function (usb_link_response_bind); it rebinds the
     * whole descriptor (status 0, body_cap = slot capacity or 0).  A failed
     * slot leaves the descriptor unbound (body NULL, body_cap 0) so callers
     * fail safely without dereferencing it. */
    bool bound = usb_link_response_bind(resp, slot);
    if (!bound) {
        return false;
    }
    if (resp->body == NULL) {
        return false;
    }
    if (resp->body_cap == 0) {
        return false;
    }
    resp->status = 0;
    resp->body[0] = '\0';
    return true;
}

/* Command responses share one PSRAM slot owned by the single cmd task. */
static link_response_t s_command_resp;

static bool resp_bind_command(link_response_t *resp)
{
    if (!resp_bind(&s_command_resp, RESP_SLOT_COMMAND)) {
        return false;
    }
    *resp = s_command_resp;
    return true;
}

static bool gateway_command_result(const char *command, const char *params_json,
                                   link_response_t *resp, int timeout_ms,
                                   esp_err_t *out_link_err,
                                   usb_link_perf_t *out_perf)
{
    char request[1280];
    if (out_link_err != NULL) {
        *out_link_err = ESP_OK;
    }
    if (out_perf != NULL) {
        memset(out_perf, 0, sizeof(*out_perf));
    }
    if (resp == NULL || resp->body == NULL || resp->body_cap == 0) {
        return false;
    }
    resp->status = 0;
    resp->body[0] = '\0';
    snprintf(request, sizeof(request), "{\"command\":\"%s\",\"params\":%s}",
             command, params_json ? params_json : "{}");
    esp_err_t err = usb_link_request("POST", "/api/command", request, NULL, false, resp,
                                     timeout_ms, out_perf);
    if (out_link_err != NULL) {
        *out_link_err = err;
    }
    if (err != ESP_OK) {
        return false;
    }
    return resp->status == 200;
}

static bool gateway_command(const char *command, const char *params_json,
                            link_response_t *resp, int timeout_ms)
{
    if (resp == NULL || resp->body == NULL) {
        return false;
    }
    return gateway_command_result(command, params_json, resp, timeout_ms, NULL, NULL);
}

static const char *error_message_from(const link_response_t *resp, char *buf, size_t size)
{
    if (buf == NULL || size == 0) {
        return "request failed";
    }
    if (resp == NULL || resp->body == NULL) {
        snprintf(buf, size, "%s", "request failed");
        return buf;
    }
    cJSON *root = cJSON_Parse(resp->body);
    const char *message = "request failed";
    if (root != NULL) {
        const cJSON *error = cJSON_GetObjectItem(root, "error");
        if (cJSON_IsObject(error)) {
            const cJSON *m = cJSON_GetObjectItem(error, "message");
            if (cJSON_IsString(m)) {
                message = m->valuestring;
            }
        }
        /* cJSON tree owns the string; copy before delete. */
        snprintf(buf, size, "%s", message);
        cJSON_Delete(root);
        return buf;
    }
    snprintf(buf, size, "%s", message);
    return buf;
}

static const cJSON *result_of(const cJSON *root)
{
    const cJSON *result = cJSON_GetObjectItem(root, "result");
    return cJSON_IsObject(result) ? result : NULL;
}

/* ---------- USB link callbacks ---------- */

static void on_bin(const char *meta_json, const uint8_t *data, size_t len)
{
    (void)meta_json;
    if (data == NULL || len == 0 || len > JPEG_BUF_MAX ||
        s_jpeg_buf == NULL || s_frame_sem == NULL) {
        return;
    }
    memcpy(s_jpeg_buf, data, len);
    s_jpeg_len = len;
    xSemaphoreGive(s_frame_sem);
}

/* ---------- worker: camera status ---------- */

static void refresh_optics_profiles(void);
static void refresh_angular_scale(void);
static void target_lock_force_recheck(void);

/* Phase 12B: state tied to the old camera must never survive an identity
 * change.  Locked identity (target lock) is preserved but its old position /
 * offset is cleared; WCS/validity/overlay/angular scale/optics geometry are
 * invalidated until a fresh query against the new camera says otherwise. */
static void camera_reset_astro_state_locked(void)
{
    s_overlay_epoch++;
    if (s_state.lock.active) {
        lock_clear_position_locked(&s_state.lock);
    }
    s_state.img_w = 0;
    s_state.img_h = 0;
    s_state.src_img_w = 0;
    s_state.src_img_h = 0;
    s_state.cam_w = 0;
    s_state.cam_h = 0;
    s_state.overlay_valid = false;
    s_state.target_n = 0;
    s_state.solving = false;
    s_state.validity_seen = false;
    s_state.solution_state = SOLVE_VAL_NO_SOLUTION;
    s_state.solution_reason[0] = '\0';
    s_state.solution_solved_at[0] = '\0';
    s_state.solution_id[0] = '\0';
    s_state.solution_age_known = false;
    s_state.validity_last_host_ok_ms = 0;
    s_state.validity_requires_resolve = false;
    s_state.validity_rejected_id[0] = '\0';
    s_state.field_motion_verified = false;
    s_state.solve_done_ms = 0;
    s_state.solve_text[0] = '\0';
    uint32_t gen = s_state.angular_scale.generation + 1u;
    memset(&s_state.angular_scale, 0, sizeof(s_state.angular_scale));
    s_state.angular_scale.generation = gen;
    s_state.optics.have_current_geometry = false;
    s_state.optics.active_point_valid = false;
    s_state.optics.current_w = 0;
    s_state.optics.current_h = 0;
    s_state.optics.active_x = 0.0f;
    s_state.optics.active_y = 0.0f;
    snprintf(s_state.optics.active_state, sizeof(s_state.optics.active_state),
             "uncalibrated");
}

static void camera_reset_controls_locked(void)
{
    /* Never carry an old camera's Exposure/Gain values or ranges over to a
     * different camera; the next camera.get readback supplies real values. */
    s_state.exp_avail = false;
    s_state.exp_n = 0;
    s_state.exp_value = 0.0f;
    s_state.gain_avail = false;
    s_state.gain_n = 0;
    s_state.gain_value = 0.0f;
    s_state.gain_range_known = false;
    s_state.gain_min = 0.0f;
    s_state.gain_max = 0.0f;
}

static volatile bool s_camera_actual_changed = false;

static bool parse_camera_result(const cJSON *result)
{
    if (result == NULL) {
        return false;
    }
    const cJSON *connected = cJSON_GetObjectItem(result, "connected");
    const cJSON *controls = cJSON_GetObjectItem(result, "controls");
    const cJSON *exp_ctl = controls ? cJSON_GetObjectItem(controls, "Exposure") : NULL;
    const cJSON *gain_ctl = controls ? cJSON_GetObjectItem(controls, "Gain") : NULL;
    const cJSON *cam_name = cJSON_GetObjectItem(result, "camera");
    const cJSON *device_id = cJSON_GetObjectItem(result, "device_id");
    const cJSON *build = cJSON_GetObjectItem(result, "build");
    const cJSON *device_state = cJSON_GetObjectItem(result, "device_state");
    bool connected_now = cJSON_IsTrue(connected);
    char new_name[FINDER_CAMERA_NAME_MAX] = "";
    char new_id[FINDER_CAMERA_ID_MAX] = "";
    if (cJSON_IsString(cam_name) && cam_name->valuestring != NULL) {
        snprintf(new_name, sizeof(new_name), "%s", cam_name->valuestring);
    }
    if (cJSON_IsString(device_id) && device_id->valuestring != NULL) {
        snprintf(new_id, sizeof(new_id), "%s", device_id->valuestring);
    }
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    bool new_known = connected_now && new_name[0] != '\0';
    bool changed = false;
    if (s_state.camera_actual_known || new_known) {
        if (!s_state.camera_actual_known || !new_known ||
            strcmp(s_state.camera_actual_name, new_name) != 0 ||
            strcmp(s_state.camera_device_id, new_id) != 0) {
            changed = true;
        }
    }
    if (changed) {
        camera_reset_astro_state_locked();
        camera_reset_controls_locked();
    }
    s_state.camera_actual_known = new_known;
    if (new_known) {
        snprintf(s_state.camera_actual_name, sizeof(s_state.camera_actual_name),
                 "%s", new_name);
        snprintf(s_state.camera_device_id, sizeof(s_state.camera_device_id),
                 "%s", new_id);
    } else {
        s_state.camera_actual_name[0] = '\0';
        s_state.camera_device_id[0] = '\0';
    }
    s_state.camera_ok = connected_now;
    s_state.camera_poll_ok = true;
    s_state.camera_updated_ms = esp_timer_get_time() / 1000;
    snprintf(s_state.camera_name, sizeof(s_state.camera_name), "%s", new_name);
    if (cJSON_IsString(build) && build->valuestring != NULL && build->valuestring[0] != '\0') {
        snprintf(s_state.adapter_build, sizeof(s_state.adapter_build), "%s", build->valuestring);
    }
    if (cJSON_IsString(device_state) && device_state->valuestring != NULL &&
        strcmp(device_state->valuestring, "missing") == 0) {
        s_state.camera_device_state = FINDER_DIAG_CAM_STATE_MISSING;
    } else if (cJSON_IsString(device_state) && device_state->valuestring != NULL &&
               strcmp(device_state->valuestring, "not_open") == 0) {
        s_state.camera_device_state = FINDER_DIAG_CAM_STATE_NOT_OPEN;
    } else if (cJSON_IsString(device_state) && device_state->valuestring != NULL &&
               strcmp(device_state->valuestring, "open") == 0) {
        s_state.camera_device_state = FINDER_DIAG_CAM_STATE_OPEN;
    } else if (!cJSON_IsString(device_state)) {
        s_state.camera_device_state = connected_now ? FINDER_DIAG_CAM_STATE_OPEN
                                                    : FINDER_DIAG_CAM_STATE_NONE;
    }
    if (exp_ctl != NULL) {
        const cJSON *v = cJSON_GetObjectItem(exp_ctl, "value");
        const cJSON *mn = cJSON_GetObjectItem(exp_ctl, "min");
        const cJSON *mx = cJSON_GetObjectItem(exp_ctl, "max");
        const cJSON *av = cJSON_GetObjectItem(exp_ctl, "available");
        s_state.exp_avail = cJSON_IsNumber(v) && (!av || cJSON_IsTrue(av));
        if (cJSON_IsNumber(v)) {
            s_state.exp_value = (float)v->valuedouble;
            float min_v = cJSON_IsNumber(mn) ? (float)mn->valuedouble : 0.0f;
            float max_v = cJSON_IsNumber(mx) ? (float)mx->valuedouble : 10000.0f;
            static const float candidates[MAX_PRESETS] = FINDER_EXP_PRESETS;
            int n = 0;
            for (int i = 0; i < MAX_PRESETS; i++) {
                if (candidates[i] >= min_v - 0.0001f && candidates[i] <= max_v + 0.0001f) {
                    s_state.exp_vals[n++] = candidates[i];
                }
            }
            s_state.exp_n = n;
        }
    }
    if (gain_ctl != NULL) {
        const cJSON *v = cJSON_GetObjectItem(gain_ctl, "value");
        const cJSON *mn = cJSON_GetObjectItem(gain_ctl, "min");
        const cJSON *mx = cJSON_GetObjectItem(gain_ctl, "max");
        const cJSON *av = cJSON_GetObjectItem(gain_ctl, "available");
        s_state.gain_avail = cJSON_IsNumber(v) && (!av || cJSON_IsTrue(av));
        if (cJSON_IsNumber(v)) {
            s_state.gain_value = (float)v->valuedouble;
            float min_v = cJSON_IsNumber(mn) ? (float)mn->valuedouble : 0.0f;
            float max_v = cJSON_IsNumber(mx) ? (float)mx->valuedouble : 1000.0f;
            s_state.gain_range_known = cJSON_IsNumber(mn) && cJSON_IsNumber(mx) &&
                                       max_v >= min_v;
            s_state.gain_min = min_v;
            s_state.gain_max = max_v;
            s_state.gain_n = finder_gain_build_presets(min_v, max_v,
                                                       s_state.gain_vals,
                                                       MAX_GAIN_PRESETS);
        }
    }
    if (changed) {
        s_camera_actual_changed = true;
    }
    xSemaphoreGive(s_state_lock);
    return true;
}

static void camera_post_snapshot_service(void);

static bool refresh_camera(void)
{
    static link_response_t resp;
    if (!resp_bind(&resp, RESP_SLOT_REFRESH_CAMERA)) {
        return false;
    }
    if (!usb_link_has_secret()) {
        return false;
    }
    if (!gateway_command("camera.get", "{}", &resp, CAMERA_TIMEOUT_MS)) {
        return false;
    }
    cJSON *root = cJSON_Parse(resp.body);
    if (root == NULL) {
        return false;
    }
    const cJSON *result = result_of(root);
    bool ok = parse_camera_result(result);
    cJSON_Delete(root);
    if (ok) {
        camera_post_snapshot_service();
    }
    return ok;
}

/* ---------- Phase 12B: camera list / explicit selection / hardware startup ---
 *
 * SharpCap remains the sole owner of camera drivers and selection.  The
 * device only asks SharpCap's existing camera.list / camera.select surface
 * after an explicit user confirmation and then verifies the actual state via
 * camera.get.  It never selects a camera automatically, never resends a
 * timed-out select, never sends mount/focuser/capture commands, and never
 * stops another client's preview session. */

static uint32_t s_camera_list_req_seq = 0;
static uint32_t s_camera_reconcile_attempts = 0;

static bool json_response_ok(const link_response_t *resp)
{
    if (resp == NULL || resp->status != 200) {
        return false;
    }
    cJSON *root = cJSON_Parse(resp->body);
    if (root == NULL) {
        return false;
    }
    bool ok = cJSON_IsTrue(cJSON_GetObjectItem(root, "ok"));
    cJSON_Delete(root);
    return ok;
}

static const char *camera_response_error(const link_response_t *resp,
                                         char *buf, size_t size)
{
    if (buf == NULL || size == 0) {
        return "";
    }
    buf[0] = '\0';
    if (resp->status == 0) {
        snprintf(buf, size, "No reply from Gateway");
        return buf;
    }
    cJSON *root = cJSON_Parse(resp->body);
    if (root != NULL) {
        const cJSON *error = cJSON_GetObjectItem(root, "error");
        const char *message = NULL;
        const char *code = NULL;
        if (cJSON_IsObject(error)) {
            const cJSON *m = cJSON_GetObjectItem(error, "message");
            const cJSON *c = cJSON_GetObjectItem(error, "code");
            if (cJSON_IsString(c)) code = c->valuestring;
            if (cJSON_IsString(m)) message = m->valuestring;
        } else if (cJSON_IsString(error)) {
            message = error->valuestring;
        }
        if (message != NULL && message[0] != '\0') {
            if (code != NULL && code[0] != '\0' &&
                strcmp(code, "busy") != 0 && strcmp(code, "camera_list_changed") != 0 &&
                strcmp(code, "invalid_params") != 0) {
                snprintf(buf, size, "%.*s: %.60s", 24, code, message);
            } else {
                snprintf(buf, size, "%s", message);
            }
        } else if (code != NULL && code[0] != '\0') {
            snprintf(buf, size, "%s", code);
        } else {
            cJSON_Delete(root);
            error_message_from(resp, buf, size);
            return buf;
        }
        cJSON_Delete(root);
        return buf;
    }
    snprintf(buf, size, "Gateway HTTP %d", resp->status);
    return buf;
}

static void camera_pref_load_into_model(void)
{
    finder_camera_pref_t pref;
    esp_err_t err = finder_camera_store_load(&pref);
    if (err != ESP_OK) {
        finder_camera_pref_defaults(&pref);
    }
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_camera_set_pref(&s_camera_model, &pref);
    xSemaphoreGive(s_state_lock);
    FINDER_LOGD(FINDER_TAG_APP, "camera pref %s", pref.valid ? "loaded" : "none");
}

static bool camera_pref_save(const finder_camera_pref_t *pref)
{
    if (pref == NULL || !pref->valid) {
        return false;
    }
    esp_err_t err = finder_camera_store_save(pref);
    if (err != ESP_OK) {
        ESP_LOGW(FINDER_TAG_APP, "camera pref save failed: %s",
                 esp_err_to_name(err));
        return false;
    }
    return true;
}

static bool camera_model_actual_same_locked(const finder_camera_model_t *m,
                                            const char *name, const char *id)
{
    if (m == NULL || !m->selected_known || name == NULL || name[0] == '\0') {
        return false;
    }
    if (m->selected_name[0] != '\0' && strcmp(m->selected_name, name) != 0) {
        return false;
    }
    if (m->selected_has_id) {
        return id != NULL && id[0] != '\0' &&
               strcmp(m->selected_device_id, id) == 0;
    }
    return id == NULL || id[0] == '\0';
}

/* Reflect real camera.get readback into the camera model.  Astro/control
 * reset on identity change already happened inside parse_camera_result(). */
static void camera_sync_model_from_actual(void)
{
    char name[FINDER_CAMERA_NAME_MAX];
    char id[FINDER_CAMERA_ID_MAX];
    bool connected = false;
    bool known = false;
    uint8_t dev = FINDER_DIAG_CAM_STATE_NONE;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    connected = s_state.camera_ok;
    known = s_state.camera_actual_known;
    dev = s_state.camera_device_state;
    snprintf(name, sizeof(name), "%s", s_state.camera_actual_name);
    snprintf(id, sizeof(id), "%s", s_state.camera_device_id);
    xSemaphoreGive(s_state_lock);

    bool usable = connected && known && name[0] != '\0' &&
                  dev != FINDER_DIAG_CAM_STATE_MISSING &&
                  dev != FINDER_DIAG_CAM_STATE_NOT_OPEN;
    bool external_note = false;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_camera_model_t *m = &s_camera_model;
    finder_camera_phase_t phase = m->phase;
    if (phase == FINDER_CAM_PHASE_OPEN_PENDING ||
        phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED ||
        phase == FINDER_CAM_PHASE_CAMERA_SELECTED ||
        phase == FINDER_CAM_PHASE_WAITING_FOR_FRAME ||
        phase == FINDER_CAM_PHASE_OPEN_CONFIRM) {
        xSemaphoreGive(s_state_lock);
        return;
    }
    if (!usable) {
        if (phase == FINDER_CAM_PHASE_READY || m->selected_known) {
            finder_camera_note_no_camera(m);
            m->note[0] = '\0';
        } else if (phase == FINDER_CAM_PHASE_ERROR && !m->target_valid) {
            finder_camera_note_no_camera(m);
        }
    } else {
        if (phase == FINDER_CAM_PHASE_ERROR && m->target_valid) {
            /* Failed selection with a retry target: keep the error panel
             * while the old camera remains usable and preview is restored. */
            xSemaphoreGive(s_state_lock);
            return;
        }
        bool same = phase == FINDER_CAM_PHASE_READY &&
                    camera_model_actual_same_locked(m, name, id);
        if (!same) {
            external_note = phase == FINDER_CAM_PHASE_READY && m->selected_known;
            finder_camera_note_ready(m, name, id);
            if (external_note) {
                snprintf(m->note, sizeof(m->note), "Camera changed outside this device");
            } else {
                m->note[0] = '\0';
            }
        }
    }
    xSemaphoreGive(s_state_lock);
    if (external_note) {
        state_set_message("Camera changed externally");
    }
}

/* Run after a fresh snapshot: consume identity-change side effects once. */
static void camera_post_snapshot_service(void)
{
    bool changed = s_camera_actual_changed;
    if (changed) {
        s_camera_actual_changed = false;
        target_lock_force_recheck();
        refresh_optics_profiles();
        refresh_angular_scale();
    }
    camera_sync_model_from_actual();
}

/* Read-only mount.status poll (never sends a mount command). */
static void refresh_mount_status(void)
{
    static link_response_t resp;
    if (!resp_bind(&resp, RESP_SLOT_MOUNT_STATUS)) {
        return;
    }
    if (!usb_link_has_secret()) {
        return;
    }
    bool polled = gateway_command("mount.status", "{}", &resp, MOUNT_STATUS_TIMEOUT_MS);
    bool response_ok = false;
    bool selected = false;
    int connected = -1;
    if (polled && resp.status == 200) {
        cJSON *root = cJSON_Parse(resp.body);
        if (root != NULL) {
            if (cJSON_IsTrue(cJSON_GetObjectItem(root, "ok"))) {
                const cJSON *result = result_of(root);
                const cJSON *mount = result ? cJSON_GetObjectItem(result, "mount") : NULL;
                if (cJSON_IsObject(mount)) {
                    response_ok = true;
                    selected = cJSON_IsTrue(cJSON_GetObjectItem(mount, "selected"));
                    const cJSON *connection = cJSON_GetObjectItem(mount, "connection");
                    const cJSON *identity = cJSON_GetObjectItem(mount, "identity");
                    const cJSON *state = cJSON_GetObjectItem(mount, "state");
                    bool conn_conf = connection &&
                        cJSON_IsTrue(cJSON_GetObjectItem(connection, "connected_confirmed"));
                    bool disc_conf = connection &&
                        cJSON_IsTrue(cJSON_GetObjectItem(connection, "disconnected_confirmed"));
                    if (conn_conf) {
                        connected = 1;
                    } else if (disc_conf) {
                        connected = 0;
                    } else {
                        bool any_true = false;
                        bool any_false = false;
                        const cJSON *flags[3] = {
                            identity ? cJSON_GetObjectItem(identity, "connected") : NULL,
                            identity ? cJSON_GetObjectItem(identity, "sharpcap_connected") : NULL,
                            state ? cJSON_GetObjectItem(state, "connected") : NULL,
                        };
                        for (int i = 0; i < 3; i++) {
                            const cJSON *f = flags[i];
                            if (cJSON_IsTrue(f)) any_true = true;
                            if (cJSON_IsFalse(f)) any_false = true;
                        }
                        if (any_false && !any_true) {
                            connected = 0;
                        } else if (any_true && !any_false) {
                            connected = 1;
                        }
                    }
                }
            }
            cJSON_Delete(root);
        }
    }
    finder_mount_state_t state = finder_camera_classify_mount(response_ok, selected,
                                                              connected);
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    s_state.mount_poll_ok = response_ok;
    s_state.mount_updated_ms = esp_timer_get_time() / 1000;
    s_state.mount_state = (uint8_t)state;
    xSemaphoreGive(s_state_lock);
}

static void camera_mark_mount_checking(void)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    s_state.mount_state = FINDER_MOUNT_CHECKING;
    xSemaphoreGive(s_state_lock);
}

static void camera_begin_list_request(void)
{
    static link_response_t resp;
    if (!resp_bind(&resp, RESP_SLOT_CAMERA_LIST)) {
        return;
    }
    uint32_t seq;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    seq = ++s_camera_list_req_seq;
    finder_camera_list_begin(&s_camera_model, seq);
    if (s_camera_model.phase == FINDER_CAM_PHASE_NO_CAMERA ||
        s_camera_model.phase == FINDER_CAM_PHASE_ERROR) {
        finder_camera_note_list_loading(&s_camera_model);
    }
    xSemaphoreGive(s_state_lock);

    if (!gateway_command("camera.list", "{}", &resp, CAMERA_LIST_TIMEOUT_MS)) {
        char err[80];
        camera_response_error(&resp, err, sizeof(err));
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        bool loaded = s_camera_model.list_loaded;
        finder_camera_list_fail(&s_camera_model, seq, err);
        if (!loaded && s_camera_model.phase == FINDER_CAM_PHASE_LIST_LOADING) {
            finder_camera_note_no_camera(&s_camera_model);
        }
        xSemaphoreGive(s_state_lock);
        return;
    }
    cJSON *root = cJSON_Parse(resp.body);
    bool ok = root != NULL && cJSON_IsTrue(cJSON_GetObjectItem(root, "ok"));
    if (!ok) {
        char err[80];
        camera_response_error(&resp, err, sizeof(err));
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        bool loaded = s_camera_model.list_loaded;
        finder_camera_list_fail(&s_camera_model, seq, err);
        if (!loaded && s_camera_model.phase == FINDER_CAM_PHASE_LIST_LOADING) {
            finder_camera_note_no_camera(&s_camera_model);
        }
        xSemaphoreGive(s_state_lock);
        if (root) {
            cJSON_Delete(root);
        }
        return;
    }
    const cJSON *result = result_of(root);
    const cJSON *available = result ? cJSON_GetObjectItem(result, "available") : NULL;
    const cJSON *cameras = result ? cJSON_GetObjectItem(result, "cameras") : NULL;
    if (!cJSON_IsTrue(available) || !cJSON_IsArray(cameras)) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        finder_camera_list_fail(&s_camera_model, seq, "Camera list unavailable");
        xSemaphoreGive(s_state_lock);
        cJSON_Delete(root);
        return;
    }
    static finder_camera_entry_t parsed[FINDER_CAMERA_MAX];
    memset(parsed, 0, sizeof(parsed));
    int total = cJSON_GetArraySize(cameras);
    int kept = 0;
    for (int i = 0; i < total && kept < FINDER_CAMERA_MAX; i++) {
        const cJSON *item = cJSON_GetArrayItem(cameras, i);
        if (!cJSON_IsObject(item)) {
            continue;
        }
        const cJSON *idx = cJSON_GetObjectItem(item, "index");
        const cJSON *nm = cJSON_GetObjectItem(item, "device_name");
        const cJSON *id = cJSON_GetObjectItem(item, "device_id");
        if (!cJSON_IsNumber(idx) || idx->valueint < 0 ||
            !cJSON_IsString(nm) || nm->valuestring == NULL ||
            nm->valuestring[0] == '\0') {
            continue;
        }
        finder_camera_entry_t *e = &parsed[kept++];
        e->index = idx->valueint;
        snprintf(e->device_name, sizeof(e->device_name), "%s", nm->valuestring);
        if (cJSON_IsString(id) && id->valuestring != NULL && id->valuestring[0] != '\0') {
            e->has_id = true;
            snprintf(e->device_id, sizeof(e->device_id), "%s", id->valuestring);
        }
        e->selected = cJSON_IsTrue(cJSON_GetObjectItem(item, "selected"));
    }
    const cJSON *sel = cJSON_GetObjectItem(result, "selected");
    const char *selected_name = cJSON_IsString(sel) ? sel->valuestring : NULL;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    bool applied = finder_camera_list_apply(&s_camera_model, seq, kept, parsed,
                                            selected_name);
    if (applied) {
        s_camera_model.total_count = total;
        s_camera_model.list_truncated = total > s_camera_model.count;
        if (s_camera_model.phase == FINDER_CAM_PHASE_LIST_LOADING ||
            s_camera_model.phase == FINDER_CAM_PHASE_NO_CAMERA ||
            s_camera_model.phase == FINDER_CAM_PHASE_LIST_READY ||
            s_camera_model.phase == FINDER_CAM_PHASE_ERROR) {
            finder_camera_note_list_ready(&s_camera_model);
        }
    }
    xSemaphoreGive(s_state_lock);
    cJSON_Delete(root);
}

/* Stop only a preview session owned by this device.  Returns true when the
 * session is confirmed gone (ok or already absent); never stops a foreign
 * session (not_owner is treated as failure). */
static bool preview_stop_owned_session(const char *session, link_response_t *resp)
{
    if (session == NULL || session[0] == '\0') {
        return true;
    }
    char params[192];
    snprintf(params, sizeof(params),
             "{\"session_id\":\"%s\",\"owner\":\"" FINDER_PREVIEW_OWNER "\"}",
             session);
    if (!gateway_command("live_preview.stop", params, resp, PREVIEW_STOP_TIMEOUT_MS)) {
        return false;
    }
    if (json_response_ok(resp)) {
        return true;
    }
    char err[64];
    camera_response_error(resp, err, sizeof(err));
    return strcmp(err, "session_not_found") == 0 ||
           strcmp(err, "preview_not_active") == 0 ||
           strcmp(err, "preview_session_expired") == 0 ||
           strcmp(err, "preview_session_exhausted") == 0;
}

static bool camera_preview_hold_begin(void)
{
    g_preview_hold_foreign = false;
    g_preview_hold_ack = false;
    g_preview_hold = true;
    TickType_t start = xTaskGetTickCount();
    while (!g_preview_hold_ack) {
        if ((xTaskGetTickCount() - start) >
            pdMS_TO_TICKS(CAMERA_PREVIEW_HOLD_WAIT_MS)) {
            g_preview_hold = false;
            return false;
        }
        vTaskDelay(pdMS_TO_TICKS(50));
    }
    if (g_preview_hold_foreign) {
        g_preview_hold = false;
        return false;
    }
    return true;
}

static void camera_wait_first_frame_and_mark_ready(const char *name, const char *id,
                                                   const char *external_note)
{
    uint32_t baseline;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    baseline = s_preview_frame_seq;
    s_camera_wait_baseline = baseline;
    xSemaphoreGive(s_state_lock);
    /* The worker is in the middle of an explicit camera-open command; the
     * preview task must be free to start the new session and deliver the
     * first new frame while we wait. */
    s_ui_pending = false;
    g_preview_hold = false;
    g_preview_hold_ack = false;
    g_preview_hold_foreign = false;
    TickType_t start = xTaskGetTickCount();
    bool got_frame = false;
    while ((xTaskGetTickCount() - start) < pdMS_TO_TICKS(CAMERA_FRAME_WAIT_MS)) {
        if (usb_link_state() != LINK_STATE_PAIRED) {
            break;
        }
        if (s_preview_frame_seq != baseline) {
            got_frame = true;
            break;
        }
        vTaskDelay(pdMS_TO_TICKS(CAMERA_FRAME_POLL_MS));
    }
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    if (got_frame) {
        finder_camera_note_ready(&s_camera_model, name, id);
        if (external_note != NULL && external_note[0] != '\0') {
            snprintf(s_camera_model.note, sizeof(s_camera_model.note), "%s",
                     external_note);
        }
    } else {
        finder_camera_note_waiting_frame(&s_camera_model);
        snprintf(s_camera_model.note, sizeof(s_camera_model.note),
                 "Camera opened; waiting for preview frame");
    }
    xSemaphoreGive(s_state_lock);
    if (got_frame) {
        if (external_note != NULL && external_note[0] != '\0') {
            state_set_message(external_note);
        } else {
            state_set_message("Camera ready");
        }
    } else {
        state_set_message("Camera open: waiting for preview");
    }
    target_lock_force_recheck();
    refresh_optics_profiles();
    refresh_angular_scale();
}

static void camera_finalize_target_confirmed(const char *name, const char *id)
{
    finder_camera_pref_t pref;
    memset(&pref, 0, sizeof(pref));
    bool have_pref = false;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    camera_reset_astro_state_locked();
    have_pref = finder_camera_pref_from_target(&s_camera_model, &pref);
    finder_camera_note_waiting_frame(&s_camera_model);
    finder_camera_clear_target(&s_camera_model);
    snprintf(s_camera_model.note, sizeof(s_camera_model.note),
             "Camera opened; waiting for preview");
    xSemaphoreGive(s_state_lock);
    if (have_pref) {
        camera_pref_save(&pref);
    }
    target_lock_force_recheck();
    camera_wait_first_frame_and_mark_ready(name, id, NULL);
}

static void camera_finalize_external_actual(const char *name, const char *id,
                                            const char *note)
{
    char note_copy[FINDER_CAMERA_NOTE_MAX];
    snprintf(note_copy, sizeof(note_copy), "%s", note != NULL ? note : "");
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_camera_clear_target(&s_camera_model);
    finder_camera_note_waiting_frame(&s_camera_model);
    snprintf(s_camera_model.note, sizeof(s_camera_model.note), "%s", note_copy);
    xSemaphoreGive(s_state_lock);
    target_lock_force_recheck();
    camera_wait_first_frame_and_mark_ready(name, id, note_copy[0] ? note_copy : NULL);
}

/* One read-only reconciliation attempt for a timed-out select.  Never sends
 * camera.select again; only camera.get verifies what SharpCap actually did. */
static void camera_reconcile_unconfirmed_once(void)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    if (s_camera_model.phase != FINDER_CAM_PHASE_OPEN_UNCONFIRMED) {
        xSemaphoreGive(s_state_lock);
        return;
    }
    xSemaphoreGive(s_state_lock);

    bool got = refresh_camera();
    if (!got) {
        return;
    }
    char name[FINDER_CAMERA_NAME_MAX];
    char id[FINDER_CAMERA_ID_MAX];
    bool connected = false;
    bool known = false;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    connected = s_state.camera_ok;
    known = s_state.camera_actual_known;
    snprintf(name, sizeof(name), "%s", s_state.camera_actual_name);
    snprintf(id, sizeof(id), "%s", s_state.camera_device_id);
    xSemaphoreGive(s_state_lock);

    bool is_target = false;
    bool external = connected && known && name[0] != '\0';
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    if (s_camera_model.phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED) {
        is_target = connected &&
                    finder_camera_target_identity_matches(&s_camera_model, name, id);
    }
    xSemaphoreGive(s_state_lock);
    if (is_target) {
        camera_finalize_target_confirmed(name, id);
    } else if (external) {
        char note[FINDER_CAMERA_NOTE_MAX];
        snprintf(note, sizeof(note), "Actual camera differs from request: %.60s", name);
        camera_finalize_external_actual(name, id, note);
    }
}

/* Explicit user-confirmed selection.  Runs entirely on the worker task. */
static void camera_perform_open(uint32_t open_seq)
{
    static link_response_t resp;
    if (!resp_bind(&resp, RESP_SLOT_CAMERA_OPEN)) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        finder_camera_note_failed(&s_camera_model, "Internal memory unavailable");
        xSemaphoreGive(s_state_lock);
        return;
    }
    char target_name[FINDER_CAMERA_NAME_MAX] = "";
    char target_id[FINDER_CAMERA_ID_MAX] = "";
    bool target_has_id = false;
    int target_index = -1;
    bool valid = false;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    if (s_camera_model.phase == FINDER_CAM_PHASE_OPEN_PENDING &&
        s_camera_model.open_seq == open_seq && s_camera_model.target_valid) {
        valid = true;
        target_index = s_camera_model.target_index;
        target_has_id = s_camera_model.target_has_id;
        snprintf(target_name, sizeof(target_name), "%s", s_camera_model.target_name);
        snprintf(target_id, sizeof(target_id), "%s", s_camera_model.target_id);
    }
    xSemaphoreGive(s_state_lock);
    if (!valid) {
        return;
    }

    /* Build params with cJSON so long/exact device names are escaped. */
    cJSON *params = cJSON_CreateObject();
    if (params == NULL) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        finder_camera_note_failed(&s_camera_model, "Out of memory");
        xSemaphoreGive(s_state_lock);
        return;
    }
    cJSON_AddNumberToObject(params, "index", target_index);
    cJSON_AddStringToObject(params, "device_name", target_name);
    if (target_has_id && target_id[0] != '\0') {
        cJSON_AddStringToObject(params, "device_id", target_id);
    }
    char *params_text = cJSON_PrintUnformatted(params);
    cJSON_Delete(params);
    if (params_text == NULL) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        finder_camera_note_failed(&s_camera_model, "Out of memory");
        xSemaphoreGive(s_state_lock);
        return;
    }

    camera_mark_mount_checking();
    if (!camera_preview_hold_begin()) {
        bool foreign = g_preview_hold_foreign;
        g_preview_hold = false;
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        if (foreign) {
            finder_camera_note_failed(&s_camera_model,
                "Preview is in use by another client; camera switch refused");
        } else {
            finder_camera_note_failed(&s_camera_model,
                "Preview session could not be stopped; camera switch aborted");
        }
        xSemaphoreGive(s_state_lock);
        cJSON_free(params_text);
        state_set_message(foreign ? "Preview owned by another client; switch refused"
                                  : "Preview stop unconfirmed; switch aborted");
        refresh_mount_status();
        return;
    }

    bool request_ok = gateway_command("camera.select", params_text, &resp,
                                      CAMERA_SELECT_TIMEOUT_MS);
    cJSON_free(params_text);
    char err[96] = "";
    if (request_ok) {
        if (!json_response_ok(&resp)) {
            camera_response_error(&resp, err, sizeof(err));
            request_ok = false;
        }
    } else if (resp.status != 0) {
        camera_response_error(&resp, err, sizeof(err));
    }

    if (!request_ok) {
        if (resp.status == 0 || resp.status == 408 || resp.status == 502 ||
            resp.status == 503 || resp.status == 504) {
            /* Timeout / uncertain transport: SharpCap may still be opening.
             * Never resend automatically; retain identity and verify with
             * read-only camera.get reconciliation. */
            xSemaphoreTake(s_state_lock, portMAX_DELAY);
            finder_camera_note_unconfirmed(&s_camera_model,
                resp.status == 0 ? "Selection timed out; state unconfirmed"
                                 : "Selection response uncertain; state unconfirmed");
            xSemaphoreGive(s_state_lock);
            state_set_message("Camera select timed out; checking actual state");
            s_camera_reconcile_attempts = 0;
            refresh_mount_status();
            return;
        }
        if (err[0] == '\0') {
            snprintf(err, sizeof(err), "Camera open failed");
        }
        /* Definitive refusal (busy/list changed/invalid/backend error):
         * restore the old camera's preview and report the real error. */
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        finder_camera_note_failed(&s_camera_model, err);
        finder_camera_clear_target(&s_camera_model);
        xSemaphoreGive(s_state_lock);
        g_preview_hold = false;
        g_preview_hold_ack = false;
        g_preview_hold_foreign = false;
        refresh_camera();
        state_set_message(err);
        refresh_mount_status();
        return;
    }

    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_camera_note_selected(&s_camera_model);
    xSemaphoreGive(s_state_lock);
    state_set_message("Opening camera...");

    TickType_t start = xTaskGetTickCount();
    bool confirmed = false;
    bool other_connected = false;
    char actual_name[FINDER_CAMERA_NAME_MAX] = "";
    char actual_id[FINDER_CAMERA_ID_MAX] = "";
    while ((xTaskGetTickCount() - start) < pdMS_TO_TICKS(CAMERA_READY_TIMEOUT_MS)) {
        if (usb_link_state() != LINK_STATE_PAIRED) {
            break;
        }
        bool got = refresh_camera();
        if (got) {
            bool connected = false;
            bool known = false;
            char name[FINDER_CAMERA_NAME_MAX];
            char id[FINDER_CAMERA_ID_MAX];
            xSemaphoreTake(s_state_lock, portMAX_DELAY);
            connected = s_state.camera_ok;
            known = s_state.camera_actual_known;
            snprintf(name, sizeof(name), "%s", s_state.camera_actual_name);
            snprintf(id, sizeof(id), "%s", s_state.camera_device_id);
            bool match = false;
            if (s_camera_model.phase == FINDER_CAM_PHASE_CAMERA_SELECTED) {
                match = connected &&
                        finder_camera_target_identity_matches(&s_camera_model, name, id);
                if (!match && connected && known && name[0] != '\0') {
                    other_connected = true;
                }
            }
            xSemaphoreGive(s_state_lock);
            if (match) {
                confirmed = true;
                snprintf(actual_name, sizeof(actual_name), "%s", name);
                snprintf(actual_id, sizeof(actual_id), "%s", id);
                break;
            }
            if (other_connected) {
                snprintf(actual_name, sizeof(actual_name), "%s", name);
                snprintf(actual_id, sizeof(actual_id), "%s", id);
                break;
            }
        }
        vTaskDelay(pdMS_TO_TICKS(CAMERA_READY_POLL_MS));
    }

    if (confirmed) {
        camera_finalize_target_confirmed(actual_name, actual_id);
        refresh_mount_status();
        return;
    }
    if (other_connected) {
        char note[FINDER_CAMERA_NOTE_MAX];
        snprintf(note, sizeof(note), "Actual camera differs from request: %.60s", actual_name);
        camera_finalize_external_actual(actual_name, actual_id, note);
        refresh_mount_status();
        return;
    }
    /* Select returned, but camera.get did not confirm the target within the
     * bounded wait.  Keep the request identity, keep preview held and let the
     * bounded read-only reconciliation decide; never claim success. */
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_camera_note_unconfirmed(&s_camera_model,
                                   "Camera open unconfirmed; waiting for readback");
    xSemaphoreGive(s_state_lock);
    state_set_message("Camera open unconfirmed; checking actual state");
    s_camera_reconcile_attempts = 0;
    refresh_mount_status();
}

static void camera_abort_attempt(void)
{
    bool was_holding = g_preview_hold;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_camera_clear_target(&s_camera_model);
    if (s_camera_model.phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED ||
        s_camera_model.phase == FINDER_CAM_PHASE_ERROR ||
        s_camera_model.phase == FINDER_CAM_PHASE_WAITING_FOR_FRAME) {
        finder_camera_note_no_camera(&s_camera_model);
        s_camera_model.phase = FINDER_CAM_PHASE_NO_CAMERA;
        s_camera_model.selected_known = false;
        s_camera_model.selected_index = -1;
        s_camera_model.selected_name[0] = '\0';
        s_camera_model.selected_has_id = false;
        s_camera_model.selected_device_id[0] = '\0';
    }
    s_camera_model.note[0] = '\0';
    xSemaphoreGive(s_state_lock);
    if (was_holding) {
        g_preview_hold = false;
        g_preview_hold_ack = false;
        g_preview_hold_foreign = false;
    }
    /* Read-only reconciliation; never selects a replacement camera. */
    if (usb_link_state() == LINK_STATE_PAIRED) {
        refresh_camera();
    }
    s_camera_list_refresh_now = true;
}

static void camera_retry_open(void)
{
    if (usb_link_state() != LINK_STATE_PAIRED) {
        state_set_message("USB link not ready for retry");
        return;
    }
    /* First re-verify actual state: the previous timed-out select may already
     * have succeeded.  Retry never blindly resends camera.select. */
    if (refresh_camera()) {
        char name[FINDER_CAMERA_NAME_MAX] = "";
        char id[FINDER_CAMERA_ID_MAX] = "";
        bool connected = false;
        bool is_target = false;
        bool has_target = false;
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        connected = s_state.camera_ok;
        snprintf(name, sizeof(name), "%s", s_state.camera_actual_name);
        snprintf(id, sizeof(id), "%s", s_state.camera_device_id);
        has_target = s_camera_model.target_valid;
        if (connected && has_target) {
            is_target = finder_camera_target_identity_matches(&s_camera_model, name, id);
        }
        xSemaphoreGive(s_state_lock);
        if (connected && is_target) {
            camera_finalize_target_confirmed(name, id);
            refresh_mount_status();
            return;
        }
        if (connected && has_target) {
            char note[FINDER_CAMERA_NOTE_MAX];
            snprintf(note, sizeof(note), "Actual camera differs from request: %.60s", name);
            camera_finalize_external_actual(name, id, note);
            refresh_mount_status();
            return;
        }
    }
    /* Refresh SharpCap's real list, then validate the retained target once
     * against the fresh list/index/name/identity before one manual resend. */
    s_camera_list_refresh_now = false;
    camera_begin_list_request();
    uint32_t seq = 0;
    bool ready = false;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    ready = finder_camera_prepare_retry(&s_camera_model, &seq);
    xSemaphoreGive(s_state_lock);
    if (!ready) {
        state_set_message("Target camera changed; refresh and choose again");
        return;
    }
    camera_perform_open(seq);
}

/* ---------- worker: solve + overlay ---------- */

static char s_solve_job[48];

static int solution_state_from_text(const char *text)
{
    if (text == NULL) {
        return SOLVE_VAL_NO_SOLUTION;
    }
    if (strcmp(text, "FRESH") == 0) return SOLVE_VAL_FRESH;
    if (strcmp(text, "STALE") == 0) return SOLVE_VAL_STALE;
    if (strcmp(text, "UNKNOWN") == 0) return SOLVE_VAL_UNKNOWN;
    if (strcmp(text, "SOLVING") == 0) return SOLVE_VAL_SOLVING;
    if (strcmp(text, "FAILED") == 0) return SOLVE_VAL_FAILED;
    return SOLVE_VAL_NO_SOLUTION;
}

static const char *solution_prompt(uint8_t state, const char *reason)
{
    if (state == SOLVE_VAL_SOLVING) {
        return "Solving...";
    }
    if (state == SOLVE_VAL_FAILED) {
        return "Solve failed: re-solve";
    }
    if (state == SOLVE_VAL_NO_SOLUTION) {
        return "Solve required for overlay";
    }
    if (state == SOLVE_VAL_UNKNOWN) {
        return "Solve unverified: re-solve";
    }
    if (state == SOLVE_VAL_STALE) {
        const char *r = reason != NULL ? reason : "";
        if (strstr(r, "mount") != NULL) return "Solve stale: mount moved";
        if (strcmp(r, "camera_changed") == 0) return "Solve stale: camera changed";
        if (strcmp(r, "camera_disconnected") == 0) return "Solve stale: camera disconnected";
        if (strcmp(r, "geometry_changed") == 0) return "Solve stale: ROI/Binning changed";
        if (strcmp(r, "validity_timeout") == 0) return "Solve stale: age limit";
        if (strcmp(r, "host_validation_unavailable") == 0) return "Solve stale: host unavailable";
        if (strcmp(r, "link_lost") == 0) return "Solve stale: link lost";
        return "Solve stale: re-solve";
    }
    return "";
}

static void format_age_short(double age_s, char *buf, size_t n)
{
    if (age_s < 0) age_s = 0;
    if (age_s < 60.0) {
        snprintf(buf, n, "%.0fs", age_s);
    } else if (age_s < 3600.0) {
        snprintf(buf, n, "%.0fm", age_s / 60.0);
    } else {
        snprintf(buf, n, "%.0fh", age_s / 3600.0);
    }
}

static int64_t solution_age_ms(const app_state_t *snap, int64_t now_ms)
{
    if (snap->solution_age_known) {
        int64_t age = (int64_t)(snap->solution_age_s * 1000.0f) +
                      (now_ms - snap->solution_age_anchor_ms);
        return age < 0 ? 0 : age;
    }
    if (snap->solve_done_ms > 0) {
        int64_t age = now_ms - snap->solve_done_ms;
        return age < 0 ? 0 : age;
    }
    return -1;
}

/* Apply the host validity snapshot.  Any state other than FRESH hides the
 * position-dependent overlay; the previous solution is kept only as history. */
static void apply_validity_json(const cJSON *validity, bool announce_stale)
{
    if (!cJSON_IsObject(validity)) {
        return;
    }
    const cJSON *st = cJSON_GetObjectItem(validity, "state");
    if (!cJSON_IsString(st)) {
        return;
    }
    uint8_t state = (uint8_t)solution_state_from_text(st->valuestring);
    char reason[40] = "";
    char solved_at[32] = "";
    char id[44] = "";
    const cJSON *rs = cJSON_GetObjectItem(validity, "reason");
    if (cJSON_IsString(rs) && rs->valuestring != NULL) {
        snprintf(reason, sizeof(reason), "%s", rs->valuestring);
    }
    const cJSON *sa = cJSON_GetObjectItem(validity, "solved_at_utc");
    if (cJSON_IsString(sa) && sa->valuestring != NULL) {
        snprintf(solved_at, sizeof(solved_at), "%s", sa->valuestring);
    }
    const cJSON *sid = cJSON_GetObjectItem(validity, "solution_id");
    if (cJSON_IsString(sid) && sid->valuestring != NULL) {
        snprintf(id, sizeof(id), "%s", sid->valuestring);
    }
    const cJSON *age = cJSON_GetObjectItem(validity, "age_seconds");
    bool age_ok = cJSON_IsNumber(age) && age->valuedouble >= 0.0;
    float age_s = age_ok ? (float)age->valuedouble : 0.0f;
    bool motion = cJSON_IsTrue(cJSON_GetObjectItem(validity, "field_motion_verified"));
    int64_t now_ms = esp_timer_get_time() / 1000;

    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    /* R12: a USB/host link loss requires a new solve; a stale FRESH reply
     * carrying the pre-loss solution id must not restore the old mapping. */
    if (state == SOLVE_VAL_FRESH && s_state.validity_requires_resolve &&
        strcmp(id, s_state.validity_rejected_id) == 0) {
        state = SOLVE_VAL_STALE;
        snprintf(reason, sizeof(reason), "%s", "link_lost_re_solve_required");
    } else if (state == SOLVE_VAL_SOLVING || state == SOLVE_VAL_FAILED ||
               (state == SOLVE_VAL_FRESH &&
                strcmp(id, s_state.validity_rejected_id) != 0)) {
        s_state.validity_requires_resolve = false;
        s_state.validity_rejected_id[0] = '\0';
    }
    bool had = s_state.validity_seen;
    uint8_t prev = s_state.solution_state;
    s_state.validity_seen = true;
    s_state.solution_state = state;
    s_state.validity_last_host_ok_ms = now_ms;
    char prev_solution_id[sizeof(s_state.solution_id)];
    snprintf(prev_solution_id, sizeof(prev_solution_id), "%s", s_state.solution_id);
    snprintf(s_state.solution_reason, sizeof(s_state.solution_reason), "%s", reason);
    snprintf(s_state.solution_solved_at, sizeof(s_state.solution_solved_at), "%s", solved_at);
    snprintf(s_state.solution_id, sizeof(s_state.solution_id), "%s", id);
    if (s_state.lock.active &&
        (state != SOLVE_VAL_FRESH || strcmp(prev_solution_id, id) != 0)) {
        /* Identity stays locked; old offset/position/ring trust is cleared. */
        lock_clear_position_locked(&s_state.lock);
    }
    if (age_ok) {
        s_state.solution_age_s = age_s;
        s_state.solution_age_anchor_ms = now_ms;
        s_state.solution_age_known = true;
    } else if (state == SOLVE_VAL_NO_SOLUTION || state == SOLVE_VAL_FAILED ||
               state == SOLVE_VAL_SOLVING) {
        s_state.solution_age_known = false;
        s_state.solution_age_s = 0.0f;
        s_state.solution_age_anchor_ms = now_ms;
    }
    s_state.field_motion_verified = motion;
    if (state == SOLVE_VAL_SOLVING) {
        s_state.solving = true;
    }
    if (state != SOLVE_VAL_FRESH) {
        s_state.overlay_valid = false;
        s_state.target_n = 0;
    }
    xSemaphoreGive(s_state_lock);

    if (announce_stale && had && prev == SOLVE_VAL_FRESH && state != SOLVE_VAL_FRESH) {
        const char *prompt = solution_prompt(state, reason);
        if (prompt[0] != '\0') {
            state_set_message(prompt);
        }
    }
}

/* R12: board-side expiry independent of host query success.  Applies only to
 * a FRESH solve; never resurrects stale/unknown/failed state.  Clears the old
 * mapping/offset/lock position while preserving the locked target name. */
static bool check_validity_expiry(void)
{
    finder_validity_result_t res;
    bool announce = false;
    char reason[40] = "";
    int64_t now_ms = esp_timer_get_time() / 1000;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_validity_evaluate(s_state.solution_state, s_state.solution_age_known,
                             s_state.solution_age_s, s_state.solution_age_anchor_ms,
                             now_ms, s_state.validity_last_host_ok_ms,
                             FINDER_VALIDITY_TTL_MS, FINDER_VALIDITY_HOST_GRACE_MS,
                             &res);
    if (res.expired && res.state != s_state.solution_state) {
        bool had = s_state.validity_seen;
        uint8_t prev = s_state.solution_state;
        s_state.solution_state = res.state;
        snprintf(reason, sizeof(reason), "%s",
                 res.reason != NULL ? res.reason : "validity_timeout");
        snprintf(s_state.solution_reason, sizeof(s_state.solution_reason), "%s", reason);
        if (s_state.lock.active) {
            lock_clear_position_locked(&s_state.lock);
        }
        s_state.overlay_valid = false;
        s_state.target_n = 0;
        announce = had && prev == SOLVE_VAL_FRESH;
    }
    xSemaphoreGive(s_state_lock);
    if (announce) {
        state_set_message(solution_prompt(SOLVE_VAL_STALE, reason));
    }
    return announce;
}

/* R12: losing the host link withdraws live solve mapping immediately; target
 * identity remains only as a name until a new solve succeeds. */
static void validity_clear_on_link_loss(void)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    if (s_state.solution_state == SOLVE_VAL_FRESH || s_state.validity_seen) {
        if (s_state.solution_id[0] != '\0') {
            snprintf(s_state.validity_rejected_id,
                     sizeof(s_state.validity_rejected_id), "%s",
                     s_state.solution_id);
            s_state.validity_requires_resolve = true;
        }
        s_state.solution_state = SOLVE_VAL_UNKNOWN;
        snprintf(s_state.solution_reason, sizeof(s_state.solution_reason), "%s",
                 "link_lost");
        s_state.solution_age_known = false;
        s_state.validity_last_host_ok_ms = 0;
        if (s_state.lock.active) {
            lock_clear_position_locked(&s_state.lock);
        }
        s_state.overlay_valid = false;
        s_state.target_n = 0;
    }
    xSemaphoreGive(s_state_lock);
}

static bool parse_solve_coords(const cJSON *solved, char *text, size_t text_n)
{
    const cJSON *ok = solved ? cJSON_GetObjectItem(solved, "success") : NULL;
    const cJSON *pos = solved ? cJSON_GetObjectItem(solved, "position") : NULL;
    if (!cJSON_IsTrue(ok) || pos == NULL) {
        return false;
    }
    const cJSON *ra = cJSON_GetObjectItem(pos, "right_ascension_raw");
    const cJSON *dec = cJSON_GetObjectItem(pos, "declination_raw");
    if (cJSON_IsNumber(ra) && cJSON_IsNumber(dec)) {
        snprintf(text, text_n, "RA %.3fh %+.2f", ra->valuedouble, dec->valuedouble);
    } else {
        snprintf(text, text_n, "Solved");
    }
    return true;
}

static void poll_solve_once(void)
{
    static link_response_t resp;
    if (!resp_bind(&resp, RESP_SLOT_SOLVE_STATUS)) {
        return;
    }
    char params[96];
    if (s_solve_job[0] != '\0') {
        snprintf(params, sizeof(params), "{\"job_id\":\"%s\"}", s_solve_job);
    } else {
        snprintf(params, sizeof(params), "{}");
    }
    if (!gateway_command("annotation.identify.status", params, &resp, SOLVE_STATUS_TIMEOUT_MS)) {
        return;
    }
    cJSON *root = cJSON_Parse(resp.body);
    if (root == NULL) {
        return;
    }
    const cJSON *result = result_of(root);
    const cJSON *st = result ? cJSON_GetObjectItem(result, "state") : NULL;
    if (!cJSON_IsString(st)) {
        cJSON_Delete(root);
        return;
    }
    const char *state = st->valuestring;
    if (strcmp(state, "succeeded") == 0 || strcmp(state, "failed") == 0 ||
        strcmp(state, "cancelled") == 0) {
        const cJSON *solved = result ? cJSON_GetObjectItem(result, "result") : NULL;
        const cJSON *validity = result ? cJSON_GetObjectItem(result, "validity") : NULL;
        const cJSON *ok = solved ? cJSON_GetObjectItem(solved, "success") : NULL;
        char text[64] = "Solve failed";
        bool solved_ok = parse_solve_coords(solved, text, sizeof(text)) && cJSON_IsTrue(ok);
        if (!solved_ok) {
            snprintf(text, sizeof(text), "Solve failed");
        }
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        s_state.solving = false;
        strncpy(s_state.solve_text, text, sizeof(s_state.solve_text) - 1);
        s_state.solve_text[sizeof(s_state.solve_text) - 1] = '\0';
        s_state.solve_done_ms = solved_ok ? (esp_timer_get_time() / 1000) : 0;
        s_state.overlay_valid = false;
        s_state.target_n = 0;
        if (!cJSON_IsObject(validity)) {
            /* Legacy adapter fallback (no validity object): board TTL still
             * bounds it via a local age anchor; never permanent. */
            int64_t legacy_now_ms = esp_timer_get_time() / 1000;
            s_state.solution_state = solved_ok ? SOLVE_VAL_FRESH : SOLVE_VAL_FAILED;
            s_state.validity_seen = false;
            s_state.solution_age_known = solved_ok;
            s_state.solution_age_s = 0.0f;
            s_state.solution_age_anchor_ms = legacy_now_ms;
            s_state.validity_last_host_ok_ms = solved_ok ? legacy_now_ms : 0;
            s_state.field_motion_verified = false;
            if (!solved_ok && s_state.lock.active) {
                lock_clear_position_locked(&s_state.lock);
            }
        }
        xSemaphoreGive(s_state_lock);
        apply_validity_json(validity, false);
        s_solve_job[0] = '\0';
        if (cJSON_IsObject(validity)) {
            const cJSON *vst = cJSON_GetObjectItem(validity, "state");
            const cJSON *vrs = cJSON_GetObjectItem(validity, "reason");
            int vs = solution_state_from_text(cJSON_IsString(vst) ? vst->valuestring : NULL);
            if (vs != SOLVE_VAL_FRESH) {
                state_set_message(solution_prompt((uint8_t)vs,
                                                  cJSON_IsString(vrs) ? vrs->valuestring : NULL));
            } else {
                state_set_message("Solve complete (motion unverified)");
            }
        } else {
            state_set_message(solved_ok ? "Solve complete" : "Solve failed");
        }
    }
    cJSON_Delete(root);
}

/* Light periodic status poll so solve age/stale state updates even when the
 * overlay is off (the top bar must not describe a stale solve as live). */
static void poll_validity_once(void)
{
    static link_response_t resp;
    if (!resp_bind(&resp, RESP_SLOT_VALIDITY)) {
        return;
    }
    if (!gateway_command("annotation.identify.status", "{}", &resp, SOLVE_STATUS_TIMEOUT_MS)) {
        return;
    }
    cJSON *root = cJSON_Parse(resp.body);
    if (root == NULL) {
        return;
    }
    const cJSON *result = result_of(root);
    const cJSON *st = result ? cJSON_GetObjectItem(result, "state") : NULL;
    const cJSON *validity = result ? cJSON_GetObjectItem(result, "validity") : NULL;
    if (cJSON_IsObject(validity)) {
        apply_validity_json(validity, true);
    } else {
        /* Legacy adapter (no validity object): host answered, but the board
         * still enforces its own 90 s TTL from the legacy solve anchor. */
        int64_t legacy_now_ms = esp_timer_get_time() / 1000;
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        if (s_state.solution_state == SOLVE_VAL_FRESH) {
            s_state.validity_last_host_ok_ms = legacy_now_ms;
        }
        xSemaphoreGive(s_state_lock);
    }
    if (cJSON_IsString(st) && strcmp(st->valuestring, "succeeded") == 0) {
        const cJSON *solved = result ? cJSON_GetObjectItem(result, "result") : NULL;
        const cJSON *ok = solved ? cJSON_GetObjectItem(solved, "success") : NULL;
        if (cJSON_IsTrue(ok)) {
            char text[64];
            if (parse_solve_coords(solved, text, sizeof(text))) {
                xSemaphoreTake(s_state_lock, portMAX_DELAY);
                if (!s_state.solving) {
                    strncpy(s_state.solve_text, text, sizeof(s_state.solve_text) - 1);
                    s_state.solve_text[sizeof(s_state.solve_text) - 1] = '\0';
                }
                xSemaphoreGive(s_state_lock);
            }
        }
    }
    cJSON_Delete(root);
}

static void refresh_overlay(void)
{
    static link_response_t resp;
    if (!resp_bind(&resp, RESP_SLOT_OVERLAY)) {
        return;
    }
    char params[64];
    float mag;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    mag = s_state.mag_limit;
    xSemaphoreGive(s_state_lock);
    /* Always request up to the protocol maximum; the device applies the
     * Minimal(3)/Normal(8)/Explore(32) density cap after dropping off-screen
     * targets so an off-screen high-priority target cannot waste a slot. */
    int limit = MAX_TARGETS;
    snprintf(params, sizeof(params), "{\"mag_limit\":%.1f,\"limit\":%d}", mag, limit);
    uint32_t epoch = s_overlay_epoch;
    if (!gateway_command("sky.annotation.targets", params, &resp, OVERLAY_TIMEOUT_MS)) {
        char err[80];
        char msg[96];
        error_message_from(&resp, err, sizeof(err));
        snprintf(msg, sizeof(msg), "Overlay: %.80s", err);
        state_set_message(msg);
        ESP_LOGW(FINDER_TAG_APP, "%s", msg);
        return;
    }
    if (epoch != s_overlay_epoch) {
        /* A new solve started while this request was in flight; drop the
         * old overlay response rather than resurrect old labels. */
        return;
    }
    cJSON *root = cJSON_Parse(resp.body);
    if (root == NULL) {
        return;
    }
    const cJSON *result = result_of(root);
    const cJSON *stale = result ? cJSON_GetObjectItem(result, "stale") : NULL;
    const cJSON *frame = result ? cJSON_GetObjectItem(result, "frame") : NULL;
    const cJSON *targets = result ? cJSON_GetObjectItem(result, "targets") : NULL;
    const cJSON *validity = result ? cJSON_GetObjectItem(result, "validity") : NULL;
    const cJSON *reason = result ? cJSON_GetObjectItem(result, "reason") : NULL;
    int vstate = -1;
    const char *vreason = NULL;
    if (cJSON_IsObject(validity)) {
        const cJSON *vst = cJSON_GetObjectItem(validity, "state");
        const cJSON *vrs = cJSON_GetObjectItem(validity, "reason");
        if (cJSON_IsString(vst)) {
            vstate = solution_state_from_text(vst->valuestring);
        }
        if (cJSON_IsString(vrs)) {
            vreason = vrs->valuestring;
        }
    }
    if (!result || cJSON_IsTrue(stale) || !cJSON_IsArray(targets) ||
        (vstate >= 0 && vstate != SOLVE_VAL_FRESH)) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        s_state.overlay_valid = false;
        s_state.target_n = 0;
        if (vstate == SOLVE_VAL_SOLVING) {
            s_state.solving = true;
        }
        xSemaphoreGive(s_state_lock);
        apply_validity_json(validity, false);
        const cJSON *cal = result ? cJSON_GetObjectItem(result, "calibration") : NULL;
        const cJSON *fail = cal ? cJSON_GetObjectItem(cal, "failure_message") : NULL;
        char msg[96];
        if (vstate >= 0 && vstate != SOLVE_VAL_FRESH) {
            snprintf(msg, sizeof(msg), "%s",
                     solution_prompt((uint8_t)vstate, vreason));
        } else if (cJSON_IsString(fail) && fail->valuestring[0] != '\0') {
            snprintf(msg, sizeof(msg), "Overlay: %.80s", fail->valuestring);
        } else if (cJSON_IsString(reason)) {
            snprintf(msg, sizeof(msg), "Overlay: %.80s", reason->valuestring);
        } else {
            snprintf(msg, sizeof(msg), "Overlay: unavailable");
        }
        state_set_message(msg);
        ESP_LOGW(FINDER_TAG_APP, "%s", msg);
        cJSON_Delete(root);
        return;
    }
    apply_validity_json(validity, false);
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    s_state.overlay_valid = false;
    s_state.target_n = 0;
    if (frame != NULL) {
        const cJSON *fw = cJSON_GetObjectItem(frame, "width");
        const cJSON *fh = cJSON_GetObjectItem(frame, "height");
        if (cJSON_IsNumber(fw) && cJSON_IsNumber(fh)) {
            s_state.cam_w = fw->valueint;
            s_state.cam_h = fh->valueint;
        }
    }
    int n = 0;
    int count = cJSON_GetArraySize(targets);
    for (int i = 0; i < count && n < MAX_TARGETS; i++) {
        const cJSON *item = cJSON_GetArrayItem(targets, i);
        const cJSON *name = cJSON_GetObjectItem(item, "name");
        const cJSON *tid = cJSON_GetObjectItem(item, "id");
        const cJSON *ttype = cJSON_GetObjectItem(item, "type");
        const cJSON *tkind = cJSON_GetObjectItem(item, "kind");
        const cJSON *pixel = cJSON_GetObjectItem(item, "pixel");
        const cJSON *inside = cJSON_GetObjectItem(item, "inside");
        const cJSON *px = pixel ? cJSON_GetObjectItem(pixel, "x") : NULL;
        const cJSON *py = pixel ? cJSON_GetObjectItem(pixel, "y") : NULL;
        const cJSON *tmag = cJSON_GetObjectItem(item, "mag");
        const cJSON *rank = cJSON_GetObjectItem(item, "priority_rank");
        if (!cJSON_IsString(name) || !cJSON_IsNumber(px) || !cJSON_IsNumber(py)) {
            continue;
        }
        target_t *t = &s_state.targets[n++];
        memset(t, 0, sizeof(*t));
        snprintf(t->name, sizeof(t->name), "%s", name->valuestring);
        if (cJSON_IsString(tid) && tid->valuestring != NULL) {
            snprintf(t->id, sizeof(t->id), "%s", tid->valuestring);
        }
        if (cJSON_IsString(ttype) && ttype->valuestring != NULL) {
            snprintf(t->type, sizeof(t->type), "%s", ttype->valuestring);
        } else if (cJSON_IsString(tkind) && tkind->valuestring != NULL) {
            snprintf(t->type, sizeof(t->type), "%s", tkind->valuestring);
        }
        t->x = (float)px->valuedouble;
        t->y = (float)py->valuedouble;
        t->has_mag = cJSON_IsNumber(tmag) && isfinite((float)tmag->valuedouble);
        t->mag = t->has_mag ? (float)tmag->valuedouble : 99.0f;
        int pr = cJSON_IsNumber(rank) ? rank->valueint : 3;
        if (pr < 0) pr = 0;
        if (pr > 3) pr = 3;
        t->priority_rank = (uint8_t)pr;
        t->inside = cJSON_IsTrue(inside);
        t->show = true;
    }
    s_state.target_n = n;
    s_state.overlay_valid = (n > 0);
    int64_t age_ms = solution_age_ms(&s_state, esp_timer_get_time() / 1000);
    xSemaphoreGive(s_state_lock);
    char msg[96];
    if (age_ms >= 0) {
        char age[16];
        format_age_short((double)age_ms / 1000.0, age, sizeof(age));
        snprintf(msg, sizeof(msg), "Overlay: %d (solve age %s, motion unverified)", n, age);
    } else {
        snprintf(msg, sizeof(msg), "Overlay: %d targets", n);
    }
    state_set_message(msg);
    FINDER_LOGD(FINDER_TAG_APP, "%s", msg);
    cJSON_Delete(root);
}

typedef struct {
    char frame_end[48];
    bool have_frame_end;
    bool have_frame_index;
    int frame_index;
    bool reused;
    float exposure_ms;      /* <0 unknown */
    int64_t frame_age_ms;   /* <0 unknown */
    char host_state[16];
    bool have_host_state;
    bool repeat;            /* X-Frame-Repeat: identical JPEG body omitted */
    bool have_frame_size;   /* camera frame pixels (pre-ROI? post-ROI/Binning) */
    int frame_w, frame_h;
} preview_meta_t;

/* ---------- opt-in performance diagnostics (Phase 05) ----------
 * Compiled only when CONFIG_TOUCHUI_FINDER_PERF_DIAG is enabled.  The normal
 * build has no per-frame perf logging.  All durations use the local monotonic
 * clock (esp_timer_get_time); host/device clocks are never subtracted. */
#if FINDER_PERF_DIAG_ENABLED
#define PERF_REPORT_WINDOW_US 5000000LL
#define PERF_REQ_HISTORY 8u

/* R08: one record per request, keyed by the non-secret link sequence.
 * All fields are independent durations; overlapping intervals are never
 * added together.  The ring is bounded and lives in PSRAM with its owner. */
typedef struct {
    uint16_t seq;
    uint8_t kind;      /* 0 = preview, 1 = command */
    uint8_t flags;     /* bit0 = ok, bit1 = frame rendered */
    int32_t queue_wait_us;
    int32_t lock_wait_us;
    int32_t send_us;
    int32_t first_rx_us;
    int32_t rx_complete_us;
    int32_t cobs_us;
    int32_t crc_us;
    int32_t hmac_us;
    int32_t decode_us;
    int32_t red_us;
    int32_t orient_us;
    int32_t lvgl_lock_us;
    int32_t submit_us;
    int32_t total_us;
    int32_t frame_total_us;
} perf_req_record_t;

typedef struct {
    int64_t window_start_us;
    uint32_t requests, new_frames, reused_frames, errors, decode_fail;
    uint32_t new_gaps, red_frames, lock_fail, repeat_frames;
    uint32_t full_frames, retries, session_restarts;
    uint32_t rendered_frames, manual_restarts, start_fail;
    uint32_t renew_expired, renew_lost, renew_other;
    uint32_t source_changes, source_gaps;
    int64_t source_gap_sum_us, source_gap_max_us, last_source_us;
    char last_source_identity[48];
    bool have_source_identity;
    bool last_have_frame_index;
    int last_frame_index;
    int64_t last_render_us;
    finder_renew_timing_t renew_timing;
    int64_t rtt_sum_us, rtt_max_us;
    int64_t decode_sum_us, decode_max_us;
    int64_t conv_sum_us, conv_max_us;
    int64_t lock_sum_us, lock_max_us;
    int64_t swap_sum_us, swap_max_us;
    int64_t new_gap_sum_us, new_gap_max_us, last_new_us;
    uint64_t bin_bytes;
    size_t last_bytes;
    int64_t last_exposure_ms;
    char last_identity[48];
    bool have_identity;
    bool last_have_identity;
    bool last_reused;
    finder_perf_ring_t rtt_ring;
    finder_perf_ring_t link_lock_ring, link_send_ring, link_first_ring;
    finder_perf_ring_t link_rx_ring, link_cobs_ring, link_crc_ring, link_hmac_ring;
    finder_perf_ring_t decode_ring, red_ring, orient_ring, lvgl_ring, swap_ring;
    finder_perf_ring_t queue_ring, total_ring;
    perf_req_record_t last_req;
    perf_req_record_t req_hist[PERF_REQ_HISTORY];
    uint8_t req_hist_count, req_hist_next;
} perf_preview_t;

enum {
    PERF_OP_CAMERA = 0,
    PERF_OP_OVERLAY,
    PERF_OP_VALIDITY,
    PERF_OP_SOLVE,
    PERF_OP_ASSIST,
    PERF_OP_CAMERA_LIST,
    PERF_OP_MOUNT,
    PERF_OP_DIAG,
    PERF_OP_OPTICS,
    PERF_OP_ANGULAR,
    PERF_OP_TARGET_LOCK,
    PERF_OP_COUNT
};

typedef struct {
    int64_t window_start_us;
    uint32_t commands, camera_calls, overlay_calls, validity_calls, solve_calls;
    uint32_t poll_calls[PERF_OP_COUNT];
    int64_t poll_sum_us[PERF_OP_COUNT], poll_max_us[PERF_OP_COUNT];
    int64_t cmd_wait_sum_us, cmd_wait_max_us;
    int64_t cmd_exec_sum_us, cmd_exec_max_us;
    int64_t cam_sum_us, cam_max_us;
    int64_t ovl_sum_us, ovl_max_us;
    int64_t val_sum_us, val_max_us;
    int64_t solve_sum_us, solve_max_us;
    finder_perf_ring_t wait_ring, exec_ring, linklock_ring;
    finder_perf_ring_t link_send_ring, link_first_ring, link_rx_ring;
    finder_perf_ring_t link_cobs_ring, link_crc_ring, link_hmac_ring, total_ring;
    perf_req_record_t last_req;
    perf_req_record_t req_hist[PERF_REQ_HISTORY];
    uint8_t req_hist_count, req_hist_next;
} perf_cmd_t;

/* Diagnostic aggregates live in PSRAM so the opt-in perf build does not
 * starve internal RAM (mbedtls HMAC and LVGL need the internal heap). */
static perf_preview_t *s_perf_pv = NULL;
static perf_cmd_t *s_perf_cmd = NULL;

static volatile uint32_t s_perf_pv_stack = 0;
static volatile uint32_t s_perf_cmd_stack = 0;

static void perf_preview_reset(perf_preview_t *p, int64_t now_us)
{
    if (p == NULL) {
        return;
    }
    memset(p, 0, sizeof(*p));
    p->window_start_us = now_us;
}

static void perf_ring_add_us(finder_perf_ring_t *ring, int64_t value_us)
{
    if (value_us < 0) {
        value_us = 0;
    }
    if (value_us > 2000000000LL) {
        value_us = 2000000000LL;
    }
    finder_perf_ring_add(ring, (uint32_t)value_us);
}

static int32_t perf_us_clamp(int64_t value_us)
{
    if (value_us < 0) {
        return 0;
    }
    if (value_us > 2000000000LL) {
        return 2000000000;
    }
    return (int32_t)value_us;
}

static void perf_record_from_link(perf_req_record_t *r, const usb_link_perf_t *lp,
                                  uint8_t kind, int64_t queue_wait_us, bool ok)
{
    memset(r, 0, sizeof(*r));
    if (lp != NULL) {
        r->seq = lp->seq;
        r->lock_wait_us = perf_us_clamp(lp->lock_wait_us);
        r->send_us = perf_us_clamp(lp->send_us);
        r->first_rx_us = perf_us_clamp(lp->first_rx_us);
        r->rx_complete_us = perf_us_clamp(lp->rx_complete_us);
        r->cobs_us = perf_us_clamp(lp->cobs_us);
        r->crc_us = perf_us_clamp(lp->crc_us);
        r->hmac_us = perf_us_clamp(lp->hmac_us);
        r->total_us = perf_us_clamp(lp->total_us);
    }
    r->kind = kind;
    r->flags = ok ? 1u : 0u;
    r->queue_wait_us = perf_us_clamp(queue_wait_us);
}

static perf_req_record_t *perf_preview_note_record(perf_preview_t *p,
                                                   const usb_link_perf_t *lp,
                                                   int64_t queue_wait_us, bool ok)
{
    if (p == NULL || lp == NULL || !lp->valid) {
        return NULL;
    }
    perf_req_record_t *slot = &p->req_hist[p->req_hist_next];
    perf_record_from_link(slot, lp, 0u, queue_wait_us, ok);
    p->req_hist_next = (uint8_t)((p->req_hist_next + 1u) % PERF_REQ_HISTORY);
    if (p->req_hist_count < PERF_REQ_HISTORY) {
        p->req_hist_count++;
    }
    p->last_req = *slot;
    if (slot->queue_wait_us > 0) perf_ring_add_us(&p->queue_ring, slot->queue_wait_us);
    if (slot->total_us > 0) perf_ring_add_us(&p->total_ring, slot->total_us);
    return slot;
}

static void perf_cmd_note_link_stages(perf_cmd_t *p, const usb_link_perf_t *lp)
{
    if (p == NULL || lp == NULL || !lp->valid) {
        return;
    }
    if (lp->send_us > 0) perf_ring_add_us(&p->link_send_ring, lp->send_us);
    if (lp->first_rx_us > 0) perf_ring_add_us(&p->link_first_ring, lp->first_rx_us);
    if (lp->rx_complete_us > 0) perf_ring_add_us(&p->link_rx_ring, lp->rx_complete_us);
    if (lp->cobs_us > 0) perf_ring_add_us(&p->link_cobs_ring, lp->cobs_us);
    if (lp->crc_us > 0) perf_ring_add_us(&p->link_crc_ring, lp->crc_us);
    if (lp->hmac_us > 0) perf_ring_add_us(&p->link_hmac_ring, lp->hmac_us);
    if (lp->total_us > 0) perf_ring_add_us(&p->total_ring, lp->total_us);
}

static perf_req_record_t *perf_cmd_note_record(perf_cmd_t *p,
                                               const usb_link_perf_t *lp,
                                               int64_t queue_wait_us,
                                               uint8_t kind, bool ok)
{
    if (p == NULL || lp == NULL || !lp->valid) {
        return NULL;
    }
    perf_req_record_t *slot = &p->req_hist[p->req_hist_next];
    perf_record_from_link(slot, lp, kind, queue_wait_us, ok);
    p->req_hist_next = (uint8_t)((p->req_hist_next + 1u) % PERF_REQ_HISTORY);
    if (p->req_hist_count < PERF_REQ_HISTORY) {
        p->req_hist_count++;
    }
    p->last_req = *slot;
    return slot;
}

static void perf_preview_note_request(perf_preview_t *p, int64_t start_us,
                                      int64_t end_us, size_t bytes, bool ok)
{
    if (p == NULL) {
        return;
    }
    int64_t rtt = end_us - start_us;
    if (rtt < 0) rtt = 0;
    p->requests++;
    if (ok) {
        p->bin_bytes += (uint64_t)bytes;
        p->last_bytes = bytes;
        if (bytes > 0) {
            p->full_frames++;
        }
    } else {
        p->errors++;
    }
    p->rtt_sum_us += rtt;
    if (rtt > p->rtt_max_us) p->rtt_max_us = rtt;
    perf_ring_add_us(&p->rtt_ring, rtt);
}

static void perf_preview_note_link(perf_preview_t *p, const usb_link_perf_t *lp)
{
    if (p == NULL) {
        return;
    }
    if (lp == NULL) {
        return;
    }
    if (lp->lock_wait_us > 0) perf_ring_add_us(&p->link_lock_ring, lp->lock_wait_us);
    if (lp->send_us > 0) perf_ring_add_us(&p->link_send_ring, lp->send_us);
    if (lp->first_rx_us > 0) perf_ring_add_us(&p->link_first_ring, lp->first_rx_us);
    if (lp->rx_complete_us > 0) perf_ring_add_us(&p->link_rx_ring, lp->rx_complete_us);
    if (lp->cobs_us > 0) perf_ring_add_us(&p->link_cobs_ring, lp->cobs_us);
    if (lp->crc_us > 0) perf_ring_add_us(&p->link_crc_ring, lp->crc_us);
    if (lp->hmac_us > 0) perf_ring_add_us(&p->link_hmac_ring, lp->hmac_us);
}

static void perf_preview_note_retry(perf_preview_t *p)
{
    if (p == NULL) {
        return;
    }
    p->retries++;
}

static void perf_preview_note_session_restart(perf_preview_t *p)
{
    if (p == NULL) {
        return;
    }
    p->session_restarts++;
}

static void perf_preview_note_source(perf_preview_t *p, const preview_meta_t *meta,
                                     int64_t now_us)
{
    if (p == NULL || meta == NULL) {
        return;
    }
    if (meta->have_frame_index) {
        p->last_have_frame_index = true;
        p->last_frame_index = meta->frame_index;
    }
    if (!meta->have_frame_end) {
        return;
    }
    if (!p->have_source_identity ||
        strcmp(p->last_source_identity, meta->frame_end) != 0) {
        p->source_changes++;
        if (p->last_source_us > 0) {
            int64_t gap = now_us - p->last_source_us;
            if (gap < 0) gap = 0;
            p->source_gaps++;
            p->source_gap_sum_us += gap;
            if (gap > p->source_gap_max_us) p->source_gap_max_us = gap;
        }
        snprintf(p->last_source_identity, sizeof(p->last_source_identity),
                 "%s", meta->frame_end);
        p->have_source_identity = true;
        p->last_source_us = now_us;
    }
}

static void perf_preview_note_renew(perf_preview_t *p, int64_t now_us,
                                    finder_renew_kind_t kind)
{
    if (p == NULL) {
        return;
    }
    if (kind == FINDER_RENEW_EXPIRED) {
        p->renew_expired++;
    } else if (kind == FINDER_RENEW_LOST) {
        p->renew_lost++;
    } else {
        p->renew_other++;
    }
    finder_renew_timing_begin(&p->renew_timing, now_us, p->last_render_us);
}

static void perf_preview_note_manual_restart(perf_preview_t *p, int64_t now_us)
{
    if (p == NULL) {
        return;
    }
    p->manual_restarts++;
    finder_renew_timing_begin(&p->renew_timing, now_us, p->last_render_us);
}

static void perf_preview_note_start_fail(perf_preview_t *p)
{
    if (p == NULL) {
        return;
    }
    p->start_fail++;
}

static void perf_preview_note_repeat(perf_preview_t *p, const preview_meta_t *meta)
{
    if (p == NULL) {
        return;
    }
    p->reused_frames++;
    p->repeat_frames++;
    if (meta->exposure_ms >= 0.0f) {
        p->last_exposure_ms = (int64_t)meta->exposure_ms;
    }
    p->last_have_identity = meta->have_frame_end;
    p->last_reused = meta->reused;
    perf_preview_note_source(p, meta, esp_timer_get_time());
}

static void perf_preview_note_decode_fail(perf_preview_t *p)
{
    if (p == NULL) {
        return;
    }
    p->decode_fail++;
}

static void perf_preview_note_lock_fail(perf_preview_t *p)
{
    if (p == NULL) {
        return;
    }
    p->lock_fail++;
}

static void perf_preview_note_frame(perf_preview_t *p, const preview_meta_t *meta,
                                    bool red_mode, int64_t decode_us, int64_t conv_us,
                                    int64_t orient_us, int64_t lock_wait_us,
                                    int64_t swap_us, int64_t now_us)
{
    if (p == NULL) {
        return;
    }
    p->decode_sum_us += decode_us;
    if (decode_us > p->decode_max_us) p->decode_max_us = decode_us;
    perf_ring_add_us(&p->decode_ring, decode_us);
    if (red_mode) {
        p->red_frames++;
        p->conv_sum_us += conv_us;
        if (conv_us > p->conv_max_us) p->conv_max_us = conv_us;
        perf_ring_add_us(&p->red_ring, conv_us);
    }
    perf_ring_add_us(&p->orient_ring, orient_us);
    p->lock_sum_us += lock_wait_us;
    if (lock_wait_us > p->lock_max_us) p->lock_max_us = lock_wait_us;
    perf_ring_add_us(&p->lvgl_ring, lock_wait_us);
    p->swap_sum_us += swap_us;
    if (swap_us > p->swap_max_us) p->swap_max_us = swap_us;
    perf_ring_add_us(&p->swap_ring, swap_us);
    if (meta->exposure_ms >= 0.0f) {
        p->last_exposure_ms = (int64_t)meta->exposure_ms;
    }
    p->last_have_identity = meta->have_frame_end;
    p->last_reused = meta->reused;
    p->rendered_frames++;
    perf_preview_note_source(p, meta, now_us);
    p->last_render_us = now_us;
    finder_renew_timing_rendered(&p->renew_timing, now_us);
    bool is_new = false;
    if (meta->have_frame_end) {
        if (!p->have_identity || strcmp(p->last_identity, meta->frame_end) != 0) {
            is_new = true;
            snprintf(p->last_identity, sizeof(p->last_identity), "%s", meta->frame_end);
            p->have_identity = true;
        }
    } else if (!meta->reused) {
        is_new = true;
    }
    if (is_new) {
        p->new_frames++;
        if (p->last_new_us > 0) {
            int64_t gap = now_us - p->last_new_us;
            if (gap < 0) gap = 0;
            p->new_gaps++;
            p->new_gap_sum_us += gap;
            if (gap > p->new_gap_max_us) p->new_gap_max_us = gap;
        }
        p->last_new_us = now_us;
    } else if (meta->reused || meta->have_frame_end) {
        p->reused_frames++;
    }
}

static long long perf_ring_ms(const finder_perf_ring_t *ring, float fraction)
{
    uint32_t value = 0;
    if (!finder_perf_ring_percentile(ring, fraction, &value)) {
        return -1;
    }
    return (long long)((value + 500u) / 1000u);
}

static void perf_preview_maybe_report(perf_preview_t *p, int64_t now_us)
{
    if (p == NULL) {
        return;
    }
    int64_t elapsed = now_us - p->window_start_us;
    if (elapsed < PERF_REPORT_WINDOW_US) {
        return;
    }
    uint32_t ok_requests = p->requests - p->errors;
    double sec = (double)elapsed / 1000000.0;
    long long rtt_avg = p->requests ? (long long)(p->rtt_sum_us / p->requests / 1000) : 0;
    long long dec_avg = p->new_frames ? (long long)(p->decode_sum_us / p->new_frames / 1000) : 0;
    long long red_avg = p->red_frames ? (long long)(p->conv_sum_us / p->red_frames / 1000) : 0;
    long long lock_avg = p->new_frames ? (long long)(p->lock_sum_us / p->new_frames / 1000) : 0;
    long long swap_avg = p->new_frames ? (long long)(p->swap_sum_us / p->new_frames / 1000) : 0;
    long long gap_avg = p->new_gaps ? (long long)(p->new_gap_sum_us / p->new_gaps / 1000) : 0;
    long long gap_max = (long long)(p->new_gap_max_us / 1000);
    long long bin_avg = ok_requests ? (long long)(p->bin_bytes / ok_requests) : 0;
    double bin_kbs = sec > 0.0 ? ((double)p->bin_bytes / 1024.0 / sec) : 0.0;
    multi_heap_info_t heap_int_info, heap_dma_info;
    heap_caps_get_info(&heap_int_info, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    heap_caps_get_info(&heap_dma_info, MALLOC_CAP_DMA);
    ESP_LOGI(FINDER_TAG_PERF,
             "pv win=%.1fs req=%u new=%u reused=%u repeat=%u err=%u decfail=%u lockfail=%u "
             "newfps=%.2f newgap_avg=%lldms newgap_max=%lldms "
             "jpeg_avg=%lldB jpeg_last=%uB bin_kbs=%.1f "
             "rtt_avg=%lldms rtt_max=%lldms dec_avg=%lldms dec_max=%lldms "
             "red=%u red_avg=%lldms red_max=%lldms "
             "lock_avg=%lldms lock_max=%lldms swap_avg=%lldms swap_max=%lldms "
             "exp=%lldms id=%d reused=%d stack=%u cmdstack=%u heap_int=%u heap_psram=%u "
             "int_min=%u int_largest=%u alloc_fail=%u dma_free=%u dma_min=%u dma_largest=%u",
             sec, (unsigned)p->requests, (unsigned)p->new_frames,
             (unsigned)p->reused_frames, (unsigned)p->repeat_frames,
             (unsigned)p->errors,
             (unsigned)p->decode_fail, (unsigned)p->lock_fail,
             sec > 0.0 ? (double)p->new_frames / sec : 0.0,
             gap_avg, gap_max, bin_avg, (unsigned)p->last_bytes, bin_kbs,
             rtt_avg, (long long)(p->rtt_max_us / 1000),
             dec_avg, (long long)(p->decode_max_us / 1000),
             (unsigned)p->red_frames, red_avg, (long long)(p->conv_max_us / 1000),
             lock_avg, (long long)(p->lock_max_us / 1000),
             swap_avg, (long long)(p->swap_max_us / 1000),
             (long long)p->last_exposure_ms,
             p->last_have_identity ? 1 : 0, p->last_reused ? 1 : 0,
             (unsigned)s_perf_pv_stack, (unsigned)s_perf_cmd_stack,
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM),
             (unsigned)heap_int_info.minimum_free_bytes,
             (unsigned)heap_int_info.largest_free_block,
             (unsigned)finder_health_alloc_failure_count(),
             (unsigned)heap_dma_info.total_free_bytes,
             (unsigned)heap_dma_info.minimum_free_bytes,
             (unsigned)heap_dma_info.largest_free_block);
    double req_fps = sec > 0.0 ? (double)p->requests / sec : 0.0;
    double jpeg_rx_fps = sec > 0.0 ? (double)p->full_frames / sec : 0.0;
    double src_fps = sec > 0.0 ? (double)p->new_frames / sec : 0.0;
    double dup_ratio = p->requests ? (double)(p->requests - p->new_frames) / (double)p->requests : 0.0;
    struct {
        const char *name;
        const finder_perf_ring_t *ring;
    } stages[] = {
        {"rtt", &p->rtt_ring},
        {"lock", &p->link_lock_ring},
        {"first", &p->link_first_ring},
        {"rx", &p->link_rx_ring},
        {"cobs", &p->link_cobs_ring},
        {"crc", &p->link_crc_ring},
        {"hmac", &p->link_hmac_ring},
        {"dec", &p->decode_ring},
        {"red", &p->red_ring},
        {"orient", &p->orient_ring},
        {"lvgl", &p->lvgl_ring},
        {"swap", &p->swap_ring},
    };
    const char *slowest = "none";
    long long slowest_ms = -1;
    for (size_t i = 0; i < sizeof(stages) / sizeof(stages[0]); i++) {
        long long p95 = perf_ring_ms(stages[i].ring, 0.95f);
        if (p95 > slowest_ms) {
            slowest_ms = p95;
            slowest = stages[i].name;
        }
    }
    ESP_LOGI(FINDER_TAG_PERF,
             "pv_stage win=%.1fs req_fps=%.2f jpeg_rx_fps=%.2f src_fps=%.2f dup_ratio=%.2f "
             "rtt=%lld/%lldms queue=%lld/%lldms lock=%lld/%lldms first=%lld/%lldms rx=%lld/%lldms "
             "cobs=%lld/%lldms crc=%lld/%lldms hmac=%lld/%lldms "
             "dec=%lld/%lldms red=%lld/%lldms orient=%lld/%lldms lvgl=%lld/%lldms submit=%lld/%lldms "
             "swap=%lld/%lldms total=%lld/%lldms "
             "slowest=%s(%lldms) retry=%u srestart=%u "
             "lastseq=%u lastok=%u lastq=%lldms lastlock=%lldms lastsend=%lldms "
             "lastfirst=%lldms lastrx=%lldms lastdec=%lldms lastred=%lldms "
             "lastorient=%lldms lastlvgl=%lldms lastsubmit=%lldms lastframe=%lldms",
             sec, req_fps, jpeg_rx_fps, src_fps, dup_ratio,
             perf_ring_ms(&p->rtt_ring, 0.50f), perf_ring_ms(&p->rtt_ring, 0.95f),
             perf_ring_ms(&p->queue_ring, 0.50f), perf_ring_ms(&p->queue_ring, 0.95f),
             perf_ring_ms(&p->link_lock_ring, 0.50f), perf_ring_ms(&p->link_lock_ring, 0.95f),
             perf_ring_ms(&p->link_first_ring, 0.50f), perf_ring_ms(&p->link_first_ring, 0.95f),
             perf_ring_ms(&p->link_rx_ring, 0.50f), perf_ring_ms(&p->link_rx_ring, 0.95f),
             perf_ring_ms(&p->link_cobs_ring, 0.50f), perf_ring_ms(&p->link_cobs_ring, 0.95f),
             perf_ring_ms(&p->link_crc_ring, 0.50f), perf_ring_ms(&p->link_crc_ring, 0.95f),
             perf_ring_ms(&p->link_hmac_ring, 0.50f), perf_ring_ms(&p->link_hmac_ring, 0.95f),
             perf_ring_ms(&p->decode_ring, 0.50f), perf_ring_ms(&p->decode_ring, 0.95f),
             perf_ring_ms(&p->red_ring, 0.50f), perf_ring_ms(&p->red_ring, 0.95f),
             perf_ring_ms(&p->orient_ring, 0.50f), perf_ring_ms(&p->orient_ring, 0.95f),
             perf_ring_ms(&p->lvgl_ring, 0.50f), perf_ring_ms(&p->lvgl_ring, 0.95f),
             perf_ring_ms(&p->swap_ring, 0.50f), perf_ring_ms(&p->swap_ring, 0.95f),
             perf_ring_ms(&p->swap_ring, 0.50f), perf_ring_ms(&p->swap_ring, 0.95f),
             perf_ring_ms(&p->total_ring, 0.50f), perf_ring_ms(&p->total_ring, 0.95f),
             slowest, slowest_ms, (unsigned)p->retries, (unsigned)p->session_restarts,
             (unsigned)p->last_req.seq,
             (unsigned)(p->last_req.flags & 1u),
             (long long)(p->last_req.queue_wait_us / 1000),
             (long long)(p->last_req.lock_wait_us / 1000),
             (long long)(p->last_req.send_us / 1000),
             (long long)(p->last_req.first_rx_us / 1000),
             (long long)(p->last_req.rx_complete_us / 1000),
             (long long)(p->last_req.decode_us / 1000),
             (long long)(p->last_req.red_us / 1000),
             (long long)(p->last_req.orient_us / 1000),
             (long long)(p->last_req.lvgl_lock_us / 1000),
             (long long)(p->last_req.submit_us / 1000),
             (long long)(p->last_req.frame_total_us / 1000));
    long long src_gap_avg = p->source_gaps
        ? (long long)(p->source_gap_sum_us / p->source_gaps / 1000) : 0;
    long long pause_avg = p->renew_timing.recoveries
        ? (long long)(p->renew_timing.pause_sum_us / p->renew_timing.recoveries / 1000) : 0;
    long long recover_avg = p->renew_timing.recoveries
        ? (long long)(p->renew_timing.recover_sum_us / p->renew_timing.recoveries / 1000) : 0;
    long long last_src_age = p->last_source_us > 0
        ? (long long)((now_us - p->last_source_us) / 1000) : -1;
    ESP_LOGI(FINDER_TAG_PERF,
             "pv_state win=%.1fs src_known=%d src_chg=%u src_gap_avg=%lldms src_gap_max=%lldms "
             "last_src_age=%lldms rendered=%u repeat_meta=%u full=%u err=%u retry=%u "
             "renew_exp=%u renew_lost=%u renew_other=%u manual_restart=%u start_fail=%u "
             "renew_recover=%u renew_pause_avg=%lldms renew_pause_max=%lldms "
             "recover_avg=%lldms recover_max=%lldms fidx_known=%d last_fidx=%d",
             sec, p->have_source_identity ? 1 : 0, (unsigned)p->source_changes,
             src_gap_avg, (long long)(p->source_gap_max_us / 1000), last_src_age,
             (unsigned)p->rendered_frames, (unsigned)p->repeat_frames,
             (unsigned)p->full_frames, (unsigned)p->errors, (unsigned)p->retries,
             (unsigned)p->renew_expired, (unsigned)p->renew_lost,
             (unsigned)p->renew_other, (unsigned)p->manual_restarts,
             (unsigned)p->start_fail, (unsigned)p->renew_timing.recoveries,
             pause_avg, (long long)(p->renew_timing.pause_max_us / 1000),
             recover_avg, (long long)(p->renew_timing.recover_max_us / 1000),
             p->last_have_frame_index ? 1 : 0, p->last_frame_index);
    int64_t keep_last_new = p->last_new_us;
    bool keep_have = p->have_identity;
    char keep_id[48];
    memcpy(keep_id, p->last_identity, sizeof(keep_id));
    int64_t keep_last_source = p->last_source_us;
    bool keep_have_source = p->have_source_identity;
    char keep_source[48];
    memcpy(keep_source, p->last_source_identity, sizeof(keep_source));
    int64_t keep_last_render = p->last_render_us;
    bool keep_fidx = p->last_have_frame_index;
    int keep_frame_index = p->last_frame_index;
    finder_renew_timing_t keep_renew = p->renew_timing;
    perf_preview_reset(p, now_us);
    p->last_new_us = keep_last_new;
    p->have_identity = keep_have;
    memcpy(p->last_identity, keep_id, sizeof(keep_id));
    p->last_source_us = keep_last_source;
    p->have_source_identity = keep_have_source;
    memcpy(p->last_source_identity, keep_source, sizeof(keep_source));
    p->last_render_us = keep_last_render;
    p->last_have_frame_index = keep_fidx;
    p->last_frame_index = keep_frame_index;
    p->renew_timing.pending = keep_renew.pending;
    p->renew_timing.started_us = keep_renew.started_us;
    p->renew_timing.pause_base_us = keep_renew.pause_base_us;
}

static void perf_cmd_reset(perf_cmd_t *p, int64_t now_us)
{
    if (p == NULL) {
        return;
    }
    memset(p, 0, sizeof(*p));
    p->window_start_us = now_us;
}

static void perf_cmd_note_command(perf_cmd_t *p, int64_t wait_us, int64_t exec_us)
{
    if (p == NULL) {
        return;
    }
    if (wait_us < 0) wait_us = 0;
    if (exec_us < 0) exec_us = 0;
    p->commands++;
    p->cmd_wait_sum_us += wait_us;
    if (wait_us > p->cmd_wait_max_us) p->cmd_wait_max_us = wait_us;
    p->cmd_exec_sum_us += exec_us;
    if (exec_us > p->cmd_exec_max_us) p->cmd_exec_max_us = exec_us;
    perf_ring_add_us(&p->wait_ring, wait_us);
    perf_ring_add_us(&p->exec_ring, exec_us);
}

static void perf_cmd_note_link_wait(perf_cmd_t *p, int64_t wait_us)
{
    if (p == NULL) {
        return;
    }
    if (wait_us > 0) {
        perf_ring_add_us(&p->linklock_ring, wait_us);
    }
}

static void perf_cmd_note_op(perf_cmd_t *p, int kind, int64_t dur_us)
{
    if (p == NULL) {
        return;
    }
    if (dur_us < 0) dur_us = 0;
    if (kind >= 0 && kind < PERF_OP_COUNT) {
        p->poll_calls[kind]++;
        p->poll_sum_us[kind] += dur_us;
        if (dur_us > p->poll_max_us[kind]) p->poll_max_us[kind] = dur_us;
    }
    switch (kind) {
    case PERF_OP_CAMERA:
        p->camera_calls++; p->cam_sum_us += dur_us;
        if (dur_us > p->cam_max_us) p->cam_max_us = dur_us;
        break;
    case PERF_OP_OVERLAY:
        p->overlay_calls++; p->ovl_sum_us += dur_us;
        if (dur_us > p->ovl_max_us) p->ovl_max_us = dur_us;
        break;
    case PERF_OP_VALIDITY:
        p->validity_calls++; p->val_sum_us += dur_us;
        if (dur_us > p->val_max_us) p->val_max_us = dur_us;
        break;
    case PERF_OP_SOLVE:
        p->solve_calls++; p->solve_sum_us += dur_us;
        if (dur_us > p->solve_max_us) p->solve_max_us = dur_us;
        break;
    default:
        break;
    }
}

static void perf_cmd_maybe_report(perf_cmd_t *p, int64_t now_us)
{
    if (p == NULL) {
        return;
    }
    int64_t elapsed = now_us - p->window_start_us;
    if (elapsed < PERF_REPORT_WINDOW_US) {
        return;
    }
    double sec = (double)elapsed / 1000000.0;
    long long w_avg = p->commands ? (long long)(p->cmd_wait_sum_us / p->commands / 1000) : 0;
    long long e_avg = p->commands ? (long long)(p->cmd_exec_sum_us / p->commands / 1000) : 0;
    long long cam_avg = p->camera_calls ? (long long)(p->cam_sum_us / p->camera_calls / 1000) : 0;
    long long ovl_avg = p->overlay_calls ? (long long)(p->ovl_sum_us / p->overlay_calls / 1000) : 0;
    long long val_avg = p->validity_calls ? (long long)(p->val_sum_us / p->validity_calls / 1000) : 0;
    long long sol_avg = p->solve_calls ? (long long)(p->solve_sum_us / p->solve_calls / 1000) : 0;
    multi_heap_info_t heap_int_info, heap_dma_info;
    heap_caps_get_info(&heap_int_info, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    heap_caps_get_info(&heap_dma_info, MALLOC_CAP_DMA);
    ESP_LOGI(FINDER_TAG_PERF,
             "cmd win=%.1fs cmds=%u wait_avg=%lldms wait_max=%lldms exec_avg=%lldms exec_max=%lldms "
             "cam=%u/%lldms(max%lld) ovl=%u/%lldms(max%lld) valid=%u/%lldms(max%lld) solve=%u/%lldms(max%lld) "
             "stack=%u pvstack=%u heap_int=%u heap_psram=%u pvstack_hwm=%u "
             "int_min=%u int_largest=%u alloc_fail=%u dma_free=%u dma_min=%u dma_largest=%u",
             sec, (unsigned)p->commands, w_avg,
             (long long)(p->cmd_wait_max_us / 1000), e_avg,
             (long long)(p->cmd_exec_max_us / 1000),
             (unsigned)p->camera_calls, cam_avg, (long long)(p->cam_max_us / 1000),
             (unsigned)p->overlay_calls, ovl_avg, (long long)(p->ovl_max_us / 1000),
             (unsigned)p->validity_calls, val_avg, (long long)(p->val_max_us / 1000),
             (unsigned)p->solve_calls, sol_avg, (long long)(p->solve_max_us / 1000),
             (unsigned)s_perf_cmd_stack, (unsigned)s_perf_pv_stack,
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM),
             (unsigned)uxTaskGetStackHighWaterMark(NULL),
             (unsigned)heap_int_info.minimum_free_bytes,
             (unsigned)heap_int_info.largest_free_block,
             (unsigned)finder_health_alloc_failure_count(),
             (unsigned)heap_dma_info.total_free_bytes,
             (unsigned)heap_dma_info.minimum_free_bytes,
             (unsigned)heap_dma_info.largest_free_block);
    {
        const char *names[PERF_OP_COUNT] = {
            "cam", "ovl", "valid", "solve", "assist", "list", "mount",
            "diag", "optics", "angular", "lock"
        };
        ESP_LOGI(FINDER_TAG_PERF,
                 "cmd_poll win=%.1fs cam=%u/%lld/%lld ovl=%u/%lld/%lld valid=%u/%lld/%lld "
                 "solve=%u/%lld/%lld assist=%u/%lld/%lld list=%u/%lld/%lld mount=%u/%lld/%lld "
                 "diag=%u/%lld/%lld optics=%u/%lld/%lld angular=%u/%lld/%lld lock=%u/%lld/%lld",
                 sec,
                 (unsigned)p->poll_calls[PERF_OP_CAMERA], (long long)(p->poll_calls[PERF_OP_CAMERA] ? p->poll_sum_us[PERF_OP_CAMERA] / p->poll_calls[PERF_OP_CAMERA] / 1000 : 0), (long long)(p->poll_max_us[PERF_OP_CAMERA] / 1000),
                 (unsigned)p->poll_calls[PERF_OP_OVERLAY], (long long)(p->poll_calls[PERF_OP_OVERLAY] ? p->poll_sum_us[PERF_OP_OVERLAY] / p->poll_calls[PERF_OP_OVERLAY] / 1000 : 0), (long long)(p->poll_max_us[PERF_OP_OVERLAY] / 1000),
                 (unsigned)p->poll_calls[PERF_OP_VALIDITY], (long long)(p->poll_calls[PERF_OP_VALIDITY] ? p->poll_sum_us[PERF_OP_VALIDITY] / p->poll_calls[PERF_OP_VALIDITY] / 1000 : 0), (long long)(p->poll_max_us[PERF_OP_VALIDITY] / 1000),
                 (unsigned)p->poll_calls[PERF_OP_SOLVE], (long long)(p->poll_calls[PERF_OP_SOLVE] ? p->poll_sum_us[PERF_OP_SOLVE] / p->poll_calls[PERF_OP_SOLVE] / 1000 : 0), (long long)(p->poll_max_us[PERF_OP_SOLVE] / 1000),
                 (unsigned)p->poll_calls[PERF_OP_ASSIST], (long long)(p->poll_calls[PERF_OP_ASSIST] ? p->poll_sum_us[PERF_OP_ASSIST] / p->poll_calls[PERF_OP_ASSIST] / 1000 : 0), (long long)(p->poll_max_us[PERF_OP_ASSIST] / 1000),
                 (unsigned)p->poll_calls[PERF_OP_CAMERA_LIST], (long long)(p->poll_calls[PERF_OP_CAMERA_LIST] ? p->poll_sum_us[PERF_OP_CAMERA_LIST] / p->poll_calls[PERF_OP_CAMERA_LIST] / 1000 : 0), (long long)(p->poll_max_us[PERF_OP_CAMERA_LIST] / 1000),
                 (unsigned)p->poll_calls[PERF_OP_MOUNT], (long long)(p->poll_calls[PERF_OP_MOUNT] ? p->poll_sum_us[PERF_OP_MOUNT] / p->poll_calls[PERF_OP_MOUNT] / 1000 : 0), (long long)(p->poll_max_us[PERF_OP_MOUNT] / 1000),
                 (unsigned)p->poll_calls[PERF_OP_DIAG], (long long)(p->poll_calls[PERF_OP_DIAG] ? p->poll_sum_us[PERF_OP_DIAG] / p->poll_calls[PERF_OP_DIAG] / 1000 : 0), (long long)(p->poll_max_us[PERF_OP_DIAG] / 1000),
                 (unsigned)p->poll_calls[PERF_OP_OPTICS], (long long)(p->poll_calls[PERF_OP_OPTICS] ? p->poll_sum_us[PERF_OP_OPTICS] / p->poll_calls[PERF_OP_OPTICS] / 1000 : 0), (long long)(p->poll_max_us[PERF_OP_OPTICS] / 1000),
                 (unsigned)p->poll_calls[PERF_OP_ANGULAR], (long long)(p->poll_calls[PERF_OP_ANGULAR] ? p->poll_sum_us[PERF_OP_ANGULAR] / p->poll_calls[PERF_OP_ANGULAR] / 1000 : 0), (long long)(p->poll_max_us[PERF_OP_ANGULAR] / 1000),
                 (unsigned)p->poll_calls[PERF_OP_TARGET_LOCK], (long long)(p->poll_calls[PERF_OP_TARGET_LOCK] ? p->poll_sum_us[PERF_OP_TARGET_LOCK] / p->poll_calls[PERF_OP_TARGET_LOCK] / 1000 : 0), (long long)(p->poll_max_us[PERF_OP_TARGET_LOCK] / 1000));
        (void)names;
    }
    ESP_LOGI(FINDER_TAG_PERF,
             "cmd_stage win=%.1fs cmds=%u wait=%lld/%lldms exec=%lld/%lldms linklock=%lld/%lldms "
             "send=%lld/%lldms first=%lld/%lldms rx=%lld/%lldms cobs=%lld/%lldms "
             "crc=%lld/%lldms hmac=%lld/%lldms total=%lld/%lldms "
             "count=%u lastseq=%u last_ok=%u lastq=%lldms",
             sec, (unsigned)p->commands,
             perf_ring_ms(&p->wait_ring, 0.50f), perf_ring_ms(&p->wait_ring, 0.95f),
             perf_ring_ms(&p->exec_ring, 0.50f), perf_ring_ms(&p->exec_ring, 0.95f),
             perf_ring_ms(&p->linklock_ring, 0.50f), perf_ring_ms(&p->linklock_ring, 0.95f),
             perf_ring_ms(&p->link_send_ring, 0.50f), perf_ring_ms(&p->link_send_ring, 0.95f),
             perf_ring_ms(&p->link_first_ring, 0.50f), perf_ring_ms(&p->link_first_ring, 0.95f),
             perf_ring_ms(&p->link_rx_ring, 0.50f), perf_ring_ms(&p->link_rx_ring, 0.95f),
             perf_ring_ms(&p->link_cobs_ring, 0.50f), perf_ring_ms(&p->link_cobs_ring, 0.95f),
             perf_ring_ms(&p->link_crc_ring, 0.50f), perf_ring_ms(&p->link_crc_ring, 0.95f),
             perf_ring_ms(&p->link_hmac_ring, 0.50f), perf_ring_ms(&p->link_hmac_ring, 0.95f),
             perf_ring_ms(&p->total_ring, 0.50f), perf_ring_ms(&p->total_ring, 0.95f),
             (unsigned)finder_perf_ring_count(&p->exec_ring),
             (unsigned)p->last_req.seq,
             (unsigned)(p->last_req.flags & 1u),
             (long long)(p->last_req.queue_wait_us / 1000));
    perf_cmd_reset(p, now_us);
}
#endif /* FINDER_PERF_DIAG_ENABLED */

/* ---------- Phase 06: optical equipment profiles / alignment ---------- */

static link_response_t s_optics_resp;
static link_response_t s_angular_scale_resp;

static void json_copy_string(const cJSON *obj, const char *key, char *dst, size_t n)
{
    if (dst == NULL || n == 0) {
        return;
    }
    dst[0] = '\0';
    if (obj == NULL) {
        return;
    }
    const cJSON *v = cJSON_GetObjectItem(obj, key);
    if (cJSON_IsString(v) && v->valuestring != NULL) {
        snprintf(dst, n, "%s", v->valuestring);
    }
}

/* ---------- Phase 11: host diagnostics polling (worker) ---------- */

/* Ask the relay for its locally answered host diagnostics snapshot.  The
 * relay answers even while the Gateway is down; an older relay returns 403
 * or an unknown-command error and the device keeps its basic status without
 * fabricating host layer state. */
static void poll_diagnostics_once(void)
{
    static link_response_t resp;
    if (!resp_bind(&resp, RESP_SLOT_DIAGNOSTICS)) {
        return;
    }
    if (!usb_link_has_secret()) {
        return;
    }
    esp_err_t err = usb_link_request("POST", "/api/command",
                                     "{\"command\":\"host.diagnostics\",\"params\":{}}",
                                     NULL, false, &resp, FINDER_DIAG_TIMEOUT_MS, NULL);
    if (err != ESP_OK) {
        return;   /* timeout: keep the last snapshot; staleness turns layers Unknown */
    }
    if (resp.status == 401) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        finder_diag_host_clear(&s_diag_host);
        xSemaphoreGive(s_state_lock);
        return;
    }
    if (resp.status != 200) {
        if (resp.status == 403) {
            s_diag_unsupported = true;
        }
        return;
    }
    cJSON *root = cJSON_Parse(resp.body);
    if (root == NULL) {
        return;
    }
    const cJSON *result = result_of(root);
    if (!cJSON_IsObject(result)) {
        cJSON_Delete(root);
        return;
    }
    finder_diag_host_t h;
    memset(&h, 0, sizeof(h));
    const cJSON *ver = cJSON_GetObjectItem(result, "protocol_version");
    h.protocol_version = (cJSON_IsNumber(ver) && ver->valueint >= 1)
                             ? (uint16_t)ver->valueint : 0;
    if (h.protocol_version < 1u) {
        /* Unknown/old payload shape: safe degradation, no host state. */
        cJSON_Delete(root);
        return;
    }
    const cJSON *epoch = cJSON_GetObjectItem(result, "transport_epoch");
    h.transport_epoch = cJSON_IsNumber(epoch) ? (uint32_t)epoch->valuedouble : 0;
    json_copy_string(result, "relay_status", h.relay_status, sizeof(h.relay_status));
    json_copy_string(result, "gateway_status", h.gateway_status, sizeof(h.gateway_status));
    json_copy_string(result, "gateway_build", h.gateway_build, sizeof(h.gateway_build));
    json_copy_string(result, "sharpcap_status", h.sharpcap_status, sizeof(h.sharpcap_status));
    json_copy_string(result, "adapter_status", h.adapter_status, sizeof(h.adapter_status));
    json_copy_string(result, "adapter_build", h.adapter_build, sizeof(h.adapter_build));
    json_copy_string(result, "camera_status", h.camera_status, sizeof(h.camera_status));
    json_copy_string(result, "camera_name", h.camera_name, sizeof(h.camera_name));
    json_copy_string(result, "preview_status", h.preview_status, sizeof(h.preview_status));
    json_copy_string(result, "last_error_category", h.last_error_category,
                     sizeof(h.last_error_category));
    const cJSON *age = cJSON_GetObjectItem(result, "last_frame_age");
    if (cJSON_IsNumber(age) && age->valuedouble >= 0) {
        h.has_last_frame_age = true;
        h.last_frame_age_ms = (int64_t)age->valuedouble;
    }
    h.received_ms = esp_timer_get_time() / 1000;
    cJSON_Delete(root);
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    bool new_epoch = finder_diag_host_apply(&s_diag_host, &h);
    if (new_epoch) {
        /* New relay transport session: old per-link preview evidence is
         * stale and must not survive the reconnect. */
        finder_pv_reset(&s_pv_health);
    }
    xSemaphoreGive(s_state_lock);
    s_diag_unsupported = false;
}

static uint32_t diag_poll_interval_ms(void)
{
    if (s_sys_open) {
        return FINDER_DIAG_POLL_DEGRADED_MS;   /* System Status open: on demand */
    }
    if (s_diag_unsupported) {
        return FINDER_DIAG_POLL_MS;            /* old relay: no diagnostics support */
    }
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_diag_host_t h = s_diag_host;
    xSemaphoreGive(s_state_lock);
    if (!h.valid) {
        return FINDER_DIAG_POLL_DEGRADED_MS;
    }
    bool healthy = strcmp(h.gateway_status, "ready") == 0 &&
                   strcmp(h.adapter_status, "ready") == 0 &&
                   strcmp(h.sharpcap_status, "running") == 0 &&
                   strcmp(h.relay_status, "ready") == 0;
    return healthy ? FINDER_DIAG_POLL_MS : FINDER_DIAG_POLL_DEGRADED_MS;
}

static bool json_copy_point(const cJSON *obj, const char *key, float *x, float *y)
{
    if (obj == NULL) {
        return false;
    }
    const cJSON *p = cJSON_GetObjectItem(obj, key);
    if (!cJSON_IsObject(p)) {
        return false;
    }
    const cJSON *px = cJSON_GetObjectItem(p, "x");
    const cJSON *py = cJSON_GetObjectItem(p, "y");
    if (!cJSON_IsNumber(px) || !cJSON_IsNumber(py)) {
        return false;
    }
    *x = (float)px->valuedouble;
    *y = (float)py->valuedouble;
    return true;
}

static void json_copy_binning(const cJSON *obj, char *dst, size_t n)
{
    if (dst == NULL || n == 0) {
        return;
    }
    dst[0] = '\0';
    if (obj == NULL) {
        return;
    }
    const cJSON *v = cJSON_GetObjectItem(obj, "binning");
    if (cJSON_IsString(v) && v->valuestring != NULL) {
        snprintf(dst, n, "%s", v->valuestring);
    } else if (cJSON_IsNumber(v)) {
        snprintf(dst, n, "%.0f", v->valuedouble);
    }
}

/* ---------- Phase 08: event-driven target resolve (worker only) ---------- */

static const char *lock_validity_name(const app_state_t *snap)
{
    if (snap == NULL) {
        return "UNKNOWN";
    }
    if (snap->solving || (snap->validity_seen &&
                          snap->solution_state == SOLVE_VAL_SOLVING)) {
        return "SOLVING";
    }
    if (!snap->validity_seen) {
        return "UNKNOWN";
    }
    switch (snap->solution_state) {
    case SOLVE_VAL_FRESH: return "FRESH";
    case SOLVE_VAL_STALE: return "STALE";
    case SOLVE_VAL_FAILED: return "FAILED";
    case SOLVE_VAL_UNKNOWN: return "UNKNOWN";
    default: return "NO_SOLUTION";
    }
}

typedef struct {
    uint32_t lock_seq;
    uint8_t validity_seen;
    uint8_t validity_state;
    uint8_t solving;
    char solution_id[FINDER_LOCK_SOLUTION_MAX];
    char profile_id[FINDER_OPTICS_ID_MAX];
    char profile_state[24];
    char geometry_key[FINDER_OPTICS_GEOM_KEY_MAX];
    uint8_t axis_valid;
    int axis_mx, axis_my;
    int frame_w, frame_h;
} lock_context_key_t;

/* Context fingerprint: any lock identity, solve/solution, profile, calibrated
 * axis or camera frame change requires one fresh read-only resolve.  Display
 * transforms, theme, reticle/overlay toggles, zoom/pan/rotation/mirror and
 * plain preview frames are intentionally absent, so they stay local UI work. */
static void lock_build_context_key_locked(const app_state_t *st,
                                          lock_context_key_t *key)
{
    memset(key, 0, sizeof(*key));
    key->lock_seq = st->lock.seq;
    key->validity_seen = st->validity_seen ? 1u : 0u;
    key->validity_state = st->solution_state;
    key->solving = st->solving ? 1u : 0u;
    snprintf(key->solution_id, sizeof(key->solution_id), "%s", st->solution_id);
    snprintf(key->profile_id, sizeof(key->profile_id), "%s", st->optics.active_id);
    snprintf(key->profile_state, sizeof(key->profile_state), "%s",
             st->optics.active_state[0] != '\0' ? st->optics.active_state : "unavailable");
    snprintf(key->geometry_key, sizeof(key->geometry_key), "%s", st->optics.geometry_key);
    key->axis_valid = st->optics.active_point_valid ? 1u : 0u;
    key->axis_mx = (int)lroundf(st->optics.active_x * 100.0f);
    key->axis_my = (int)lroundf(st->optics.active_y * 100.0f);
    if (st->cam_w > 0 && st->cam_h > 0) {
        key->frame_w = st->cam_w;
        key->frame_h = st->cam_h;
    } else {
        key->frame_w = st->optics.current_w;
        key->frame_h = st->optics.current_h;
    }
}

static void target_lock_clear_response_if_seq(uint32_t seq)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    if (s_state.lock.active && s_state.lock.seq == seq &&
        s_state.lock.have_response) {
        lock_clear_position_locked(&s_state.lock);
        s_state.lock.resolving = true;
    } else if (s_state.lock.active && s_state.lock.seq == seq) {
        s_state.lock.resolving = false;
    }
    xSemaphoreGive(s_state_lock);
}

/* Read-only, stateless PC query performed only on lock/context changes.
 * No Sky/mount/camera state is written, and responses are applied only when
 * both the session sequence and identity still match (stale drop). */
static lock_context_key_t s_lock_last_key;
static bool s_lock_key_valid = false;

static void target_lock_force_recheck(void)
{
    s_lock_key_valid = false;
}

static void target_lock_link_changed(bool paired)
{
    /* Transient USB loss keeps the locked identity but clears trust; after
     * reconnect the next event-driven resolve runs once for current context. */
    s_lock_key_valid = false;
    if (!paired) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        if (s_state.lock.active) {
            lock_clear_position_locked(&s_state.lock);
        }
        xSemaphoreGive(s_state_lock);
    }
}

static void target_lock_resolve_service(void)
{
    static link_response_t resp;
    if (!resp_bind(&resp, RESP_SLOT_TARGET_LOCK)) {
        return;
    }

    lock_context_key_t key;
    char id[FINDER_LOCK_ID_MAX];
    uint32_t seq = 0;
    bool active = false;
    char validity_state[16];
    char solution_id[FINDER_LOCK_SOLUTION_MAX];

    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    active = s_state.lock.active;
    if (active) {
        lock_build_context_key_locked(&s_state, &key);
        if (s_lock_key_valid && memcmp(&key, &s_lock_last_key, sizeof(key)) == 0) {
            xSemaphoreGive(s_state_lock);
            return;
        }
        s_lock_last_key = key;
        s_lock_key_valid = true;
        seq = s_state.lock.seq;
        snprintf(id, sizeof(id), "%s", s_state.lock.id);
        snprintf(validity_state, sizeof(validity_state), "%s",
                 lock_validity_name(&s_state));
        snprintf(solution_id, sizeof(solution_id), "%s", s_state.solution_id);
        if (strcmp(validity_state, "FRESH") != 0 || solution_id[0] == '\0') {
            /* No trusted fresh WCS: clear old offset/pixel, keep identity.
             * Solve status is derived locally (no request needed). */
            lock_clear_position_locked(&s_state.lock);
            xSemaphoreGive(s_state_lock);
            return;
        }
        s_state.lock.resolving = true;
        xSemaphoreGive(s_state_lock);
    } else {
        s_lock_key_valid = false;
        xSemaphoreGive(s_state_lock);
        return;
    }

    cJSON *params = cJSON_CreateObject();
    if (params == NULL) {
        target_lock_clear_response_if_seq(seq);
        return;
    }
    cJSON_AddStringToObject(params, "target_id", id);
    char *params_text = cJSON_PrintUnformatted(params);
    cJSON_Delete(params);
    if (params_text == NULL) {
        target_lock_clear_response_if_seq(seq);
        return;
    }
    bool ok = gateway_command("sky.target.resolve", params_text, &resp,
                              FINDER_LOCK_RESOLVE_TIMEOUT_MS);
    cJSON_free(params_text);
    if (!ok) {
        FINDER_LOGD(FINDER_TAG_APP, "target resolve failed (%d)", (int)resp.status);
        target_lock_clear_response_if_seq(seq);
        return;
    }
    cJSON *root = cJSON_Parse(resp.body);
    const cJSON *result = root ? result_of(root) : NULL;
    if (result == NULL) {
        if (root) cJSON_Delete(root);
        target_lock_clear_response_if_seq(seq);
        return;
    }
    char result_id[FINDER_LOCK_ID_MAX];
    char status[FINDER_LOCK_STATUS_MAX];
    char result_solution[FINDER_LOCK_SOLUTION_MAX];
    char profile_id[FINDER_OPTICS_ID_MAX];
    char calibration[24];
    char geometry_key[FINDER_OPTICS_GEOM_KEY_MAX];
    char reason[FINDER_LOCK_REASON_MAX];
    char target_name[FINDER_LOCK_NAME_MAX];
    char object_type[FINDER_LOCK_TYPE_MAX];
    json_copy_string(result, "target_id", result_id, sizeof(result_id));
    json_copy_string(result, "status", status, sizeof(status));
    json_copy_string(result, "solution_id", result_solution, sizeof(result_solution));
    json_copy_string(result, "profile_id", profile_id, sizeof(profile_id));
    json_copy_string(result, "calibration_status", calibration, sizeof(calibration));
    json_copy_string(result, "geometry_key", geometry_key, sizeof(geometry_key));
    json_copy_string(result, "uncertainty_reason", reason, sizeof(reason));
    json_copy_string(result, "target_name", target_name, sizeof(target_name));
    json_copy_string(result, "object_type", object_type, sizeof(object_type));
    if (result_id[0] == '\0' || status[0] == '\0' ||
        strcasecmp(result_id, id) != 0) {
        cJSON_Delete(root);
        target_lock_clear_response_if_seq(seq);
        return;
    }
    float px = 0.0f, py = 0.0f, ax = 0.0f, ay = 0.0f;
    bool have_pixel = json_copy_point(result, "target_pixel", &px, &py) &&
                      isfinite(px) && isfinite(py);
    bool have_axis = json_copy_point(result, "axis_pixel", &ax, &ay) &&
                     isfinite(ax) && isfinite(ay);
    int frame_w = 0, frame_h = 0;
    const cJSON *frame = cJSON_GetObjectItem(result, "frame");
    if (cJSON_IsObject(frame)) {
        const cJSON *fw = cJSON_GetObjectItem(frame, "width");
        const cJSON *fh = cJSON_GetObjectItem(frame, "height");
        if (cJSON_IsNumber(fw) && cJSON_IsNumber(fh)) {
            frame_w = fw->valueint;
            frame_h = fh->valueint;
        }
    }
    const cJSON *offset = cJSON_GetObjectItem(result, "offset_arcmin");
    bool have_offset = cJSON_IsNumber(offset) &&
                       isfinite((float)offset->valuedouble) &&
                       offset->valuedouble >= 0.0;
    const cJSON *deg = cJSON_GetObjectItem(result, "offset_deg");
    bool have_deg = cJSON_IsNumber(deg) && isfinite((float)deg->valuedouble);
    const cJSON *mag = cJSON_GetObjectItem(result, "magnitude");
    bool have_mag = cJSON_IsNumber(mag) && isfinite((float)mag->valuedouble);
    bool position_valid = cJSON_IsTrue(cJSON_GetObjectItem(result, "position_valid"));
    bool in_frame = cJSON_IsTrue(cJSON_GetObjectItem(result, "in_frame"));

    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    target_lock_t *lk = &s_state.lock;
    if (!lk->active || lk->seq != seq || strcasecmp(lk->id, id) != 0) {
        /* User cleared/changed lock or started another selection while this
         * request was in flight: drop the stale response. */
        xSemaphoreGive(s_state_lock);
        cJSON_Delete(root);
        return;
    }
    lock_clear_position_locked(lk);
    lk->have_response = true;
    lk->response_seq = seq;
    snprintf(lk->target_id, sizeof(lk->target_id), "%s", result_id);
    if (target_name[0] != '\0') {
        snprintf(lk->name, sizeof(lk->name), "%s", target_name);
        snprintf(lk->target_name, sizeof(lk->target_name), "%s", target_name);
    }
    if (object_type[0] != '\0') {
        snprintf(lk->type, sizeof(lk->type), "%s", object_type);
        snprintf(lk->object_type, sizeof(lk->object_type), "%s", object_type);
    }
    if (have_mag) {
        lk->mag = (float)mag->valuedouble;
        lk->magnitude = (float)mag->valuedouble;
        lk->have_magnitude = true;
    }
    snprintf(lk->solution_id, sizeof(lk->solution_id), "%s", result_solution);
    snprintf(lk->profile_id, sizeof(lk->profile_id), "%s", profile_id);
    snprintf(lk->calibration_status, sizeof(lk->calibration_status), "%s", calibration);
    snprintf(lk->geometry_key, sizeof(lk->geometry_key), "%s", geometry_key);
    lk->axis_valid = have_axis;
    lk->axis_x = ax;
    lk->axis_y = ay;
    lk->frame_w = frame_w;
    lk->frame_h = frame_h;
    lk->host_position_valid = position_valid;
    lk->host_have_offset = have_offset;
    lk->offset_arcmin = have_offset ? (float)offset->valuedouble : 0.0f;
    lk->offset_deg = have_deg ? (float)deg->valuedouble : 0.0f;
    snprintf(lk->host_status, sizeof(lk->host_status), "%s", status);
    lk->target_pixel_valid = have_pixel;
    lk->target_px = px;
    lk->target_py = py;
    lk->in_frame = in_frame;
    snprintf(lk->uncertainty_reason, sizeof(lk->uncertainty_reason), "%s", reason);
    lk->resolving = false;
    xSemaphoreGive(s_state_lock);
    cJSON_Delete(root);
}


/* ---------- Phase 09: Solve Assist worker commands/status ---------- */

static const uint16_t k_assist_presets_ms[FINDER_ASSIST_PRESET_COUNT] = {
    500u, 1000u, 2000u, 3000u, 5000u
};

static int assist_index_from_ms(int ms)
{
    for (int i = 0; i < FINDER_ASSIST_PRESET_COUNT; i++) {
        if ((int)k_assist_presets_ms[i] == ms) {
            return i;
        }
    }
    return -1;
}

static int assist_u16_from_json(const cJSON *obj, const char *key, int fallback)
{
    const cJSON *v = obj ? cJSON_GetObjectItem(obj, key) : NULL;
    if (cJSON_IsNumber(v) && isfinite((float)v->valuedouble) &&
        v->valuedouble >= 0.0 && v->valuedouble <= 65535.0) {
        return (int)(v->valuedouble + 0.5);
    }
    return fallback;
}

/* Apply one solve.assist.status / start / cancel result object.  Status text
 * is always taken from the host transaction; the device never guesses that
 * exposure was restored just because a request returned. */
static void solve_assist_apply_result(const cJSON *result)
{
    if (!cJSON_IsObject(result)) {
        return;
    }
    static char job_id[48];
    static char state[24];
    static char outcome[64];
    static char message[64];
    static char error_code[40];
    static char error_message[96];
    static char unavailable[72];
    job_id[0] = state[0] = outcome[0] = message[0] = '\0';
    error_code[0] = error_message[0] = unavailable[0] = '\0';
    json_copy_string(result, "job_id", job_id, sizeof(job_id));
    json_copy_string(result, "state", state, sizeof(state));
    json_copy_string(result, "outcome", outcome, sizeof(outcome));
    json_copy_string(result, "message", message, sizeof(message));
    json_copy_string(result, "error_code", error_code, sizeof(error_code));
    json_copy_string(result, "error_message", error_message, sizeof(error_message));
    json_copy_string(result, "unavailable_reason", unavailable, sizeof(unavailable));
    bool active = cJSON_IsTrue(cJSON_GetObjectItem(result, "active"));
    bool terminal = cJSON_IsTrue(cJSON_GetObjectItem(result, "terminal"));
    bool cancelling = cJSON_IsTrue(cJSON_GetObjectItem(result, "cancelling"));
    bool solve_success = cJSON_IsTrue(cJSON_GetObjectItem(result, "solve_success"));
    bool restore_unconfirmed = cJSON_IsTrue(cJSON_GetObjectItem(result, "restore_unconfirmed"));
    bool presets_seen = false;
    uint16_t presets_mask = 0;
    const cJSON *presets = cJSON_GetObjectItem(result, "presets");
    if (cJSON_IsArray(presets)) {
        presets_seen = true;
        const cJSON *it = NULL;
        cJSON_ArrayForEach(it, presets) {
            if (!cJSON_IsObject(it)) continue;
            int ms = assist_u16_from_json(it, "ms", -1);
            int idx = assist_index_from_ms(ms);
            if (idx >= 0 && cJSON_IsTrue(cJSON_GetObjectItem(it, "available"))) {
                presets_mask |= (uint16_t)(1u << idx);
            }
        }
    }
    bool have_current = false;
    int current_ms = 0;
    const cJSON *exp = cJSON_GetObjectItem(result, "exposure");
    if (cJSON_IsObject(exp)) {
        int v = assist_u16_from_json(exp, "current_ms", -1);
        if (v < 0) {
            v = assist_u16_from_json(exp, "value", -1);
        }
        if (v >= 0) {
            have_current = true;
            current_ms = v;
        }
    }
    int original_ms = assist_u16_from_json(result, "original_exposure_ms", -1);
    if (!have_current && original_ms >= 0) {
        have_current = true;
        current_ms = original_ms;
    }
    int applied_ms = assist_u16_from_json(result, "applied_exposure_ms", -1);
    int preset_ms = assist_u16_from_json(result, "preset_ms", -1);
    bool ready = false;
    bool have_ready = false;
    const cJSON *rd = cJSON_GetObjectItem(result, "ready");
    if (cJSON_IsBool(rd)) {
        have_ready = true;
        ready = cJSON_IsTrue(rd);
    }
    static char solved_text[64];
    solved_text[0] = '\0';
    bool solved_ok = false;
    if (terminal && solve_success) {
        const cJSON *sres = cJSON_GetObjectItem(result, "solve_result");
        const cJSON *ok = sres ? cJSON_GetObjectItem(sres, "success") : NULL;
        solved_ok = cJSON_IsTrue(ok) && parse_solve_coords(sres, solved_text, sizeof(solved_text));
    }
    const cJSON *validity = cJSON_GetObjectItem(result, "validity");
    bool have_validity = cJSON_IsObject(validity);

    bool was_active = false;
    char prev_state[24] = "";
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    was_active = s_state.assist_active;
    snprintf(prev_state, sizeof(prev_state), "%s", s_state.assist_state);
    if (job_id[0] != '\0') {
        s_state.assist_have_job = true;
        snprintf(s_state.assist_job_id, sizeof(s_state.assist_job_id), "%s", job_id);
    }
    if (state[0] != '\0') {
        snprintf(s_state.assist_state, sizeof(s_state.assist_state), "%s", state);
    }
    s_state.assist_active = active;
    s_state.assist_cancelling = cancelling;
    s_state.assist_solve_success = solve_success;
    s_state.assist_restore_unconfirmed = restore_unconfirmed;
    snprintf(s_state.assist_outcome, sizeof(s_state.assist_outcome), "%s", outcome);
    snprintf(s_state.assist_message, sizeof(s_state.assist_message), "%s",
             message[0] != '\0' ? message : error_message);
    snprintf(s_state.assist_error_code, sizeof(s_state.assist_error_code), "%s", error_code);
    snprintf(s_state.assist_error_message, sizeof(s_state.assist_error_message), "%s",
             error_message);
    if (have_current) {
        s_state.assist_have_current = true;
        s_state.assist_current_ms = (uint16_t)current_ms;
    }
    if (original_ms >= 0) s_state.assist_original_ms = (uint16_t)original_ms;
    if (applied_ms >= 0) s_state.assist_applied_ms = (uint16_t)applied_ms;
    if (preset_ms >= 0) s_state.assist_preset_ms = (uint16_t)preset_ms;
    if (presets_seen) {
        s_state.assist_presets_seen = true;
        s_state.assist_presets_mask = presets_mask;
    }
    if (have_ready) {
        s_state.assist_ready = ready;
        snprintf(s_state.assist_unavailable, sizeof(s_state.assist_unavailable), "%s",
                 unavailable);
    } else if (terminal && have_current) {
        /* A terminal job leaves a usable camera exposure summary; allow a
         * fresh selection/start without requiring another open round-trip. */
        s_state.assist_ready = true;
        s_state.assist_unavailable[0] = '\0';
    }
    if (terminal) {
        s_state.solving = false;
        if (solved_ok) {
            snprintf(s_state.solve_text, sizeof(s_state.solve_text), "%s", solved_text);
            s_state.solve_done_ms = esp_timer_get_time() / 1000;
        } else if (solve_success) {
            snprintf(s_state.solve_text, sizeof(s_state.solve_text), "Solved");
        } else if (was_active || strcmp(prev_state, "IDLE") != 0) {
            snprintf(s_state.solve_text, sizeof(s_state.solve_text), "Solve failed");
            s_state.solve_done_ms = 0;
        }
        if (!have_validity) {
            s_state.overlay_valid = false;
            s_state.target_n = 0;
            if (!solve_success && s_state.lock.active) {
                lock_clear_position_locked(&s_state.lock);
            }
        }
    } else if (active) {
        s_state.overlay_valid = false;
        s_state.target_n = 0;
    }
    xSemaphoreGive(s_state_lock);

    if (have_validity) {
        apply_validity_json(validity, false);
    }
    if (terminal) {
        if (restore_unconfirmed) {
            assist_set_priority_message("Exposure unconfirmed");
        } else if (outcome[0] != '\0') {
            state_set_message(outcome);
        } else if (error_message[0] != '\0') {
            state_set_message(error_message);
        } else if (message[0] != '\0') {
            state_set_message(message);
        }
        if (solve_success && preset_ms >= 0) {
            int idx = assist_index_from_ms(preset_ms);
            if (idx >= 0) {
                finder_prefs_t pref;
                finder_prefs_get(&pref);
                if (pref.solve_assist_preset != (uint8_t)idx) {
                    pref.solve_assist_preset = (uint8_t)idx;
                    finder_prefs_update(&pref);
                }
            }
        }
        target_lock_force_recheck();
    }
}

static bool poll_solve_assist_once(void)
{
    static link_response_t resp;
    if (!resp_bind(&resp, RESP_SLOT_ASSIST_STATUS)) {
        return false;
    }
    if (!gateway_command("solve.assist.status", "{}", &resp,
                         FINDER_ASSIST_TIMEOUT_MS)) {
        return false;
    }
    cJSON *root = cJSON_Parse(resp.body);
    const cJSON *result = root ? result_of(root) : NULL;
    if (result != NULL) {
        solve_assist_apply_result(result);
    }
    if (root) {
        cJSON_Delete(root);
    }
    return result != NULL;
}

static void solve_assist_send_start(uint8_t idx)
{
    if (idx >= FINDER_ASSIST_PRESET_COUNT) {
        return;
    }
    bool active = false;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    active = s_state.assist_active;
    xSemaphoreGive(s_state_lock);
    if (active) {
        state_set_message("Solve Assist busy");
        return;
    }
    s_assist_message_priority = false;
    state_clear_message_prio(FINDER_MSG_PRIO_ASSIST);
    uint16_t ms = k_assist_presets_ms[idx];
    char params[64];
    snprintf(params, sizeof(params), "{\"exposure_ms\":%u}", (unsigned)ms);
    static link_response_t resp;
    if (!resp_bind(&resp, RESP_SLOT_ASSIST_START)) {
        state_set_message("Solve Assist: internal memory error");
        return;
    }
    if (!gateway_command("solve.assist.start", params, &resp,
                         FINDER_ASSIST_TIMEOUT_MS)) {
        char err[80];
        char msg[96];
        error_message_from(&resp, err, sizeof(err));
        snprintf(msg, sizeof(msg), "Solve Assist: %.80s", err);
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        s_state.assist_active = false;
        snprintf(s_state.assist_state, sizeof(s_state.assist_state), "FAILED");
        snprintf(s_state.assist_outcome, sizeof(s_state.assist_outcome), "Solve Assist unavailable");
        snprintf(s_state.assist_error_message, sizeof(s_state.assist_error_message), "%s", err);
        xSemaphoreGive(s_state_lock);
        state_set_message(msg);
        return;
    }
    cJSON *root = cJSON_Parse(resp.body);
    const cJSON *result = root ? result_of(root) : NULL;
    if (result != NULL) {
        solve_assist_apply_result(result);
        bool started = cJSON_IsTrue(cJSON_GetObjectItem(result, "active"));
        if (started) {
            xSemaphoreTake(s_state_lock, portMAX_DELAY);
            s_state.overlay_valid = false;
            s_state.target_n = 0;
            if (s_state.lock.active) {
                lock_clear_position_locked(&s_state.lock);
            }
            xSemaphoreGive(s_state_lock);
            target_lock_force_recheck();
        }
    }
    if (root) {
        cJSON_Delete(root);
    }
    s_assist_poll_now = true;
}

static void solve_assist_send_cancel(void)
{
    static link_response_t resp;
    if (!resp_bind(&resp, RESP_SLOT_ASSIST_CANCEL)) {
        state_set_message("Cancel request failed");
        return;
    }
    if (!gateway_command("solve.assist.cancel", "{}", &resp,
                         FINDER_ASSIST_TIMEOUT_MS)) {
        state_set_message("Cancel request failed");
        return;
    }
    cJSON *root = cJSON_Parse(resp.body);
    const cJSON *result = root ? result_of(root) : NULL;
    if (result != NULL) {
        solve_assist_apply_result(result);
    }
    if (root) {
        cJSON_Delete(root);
    }
    s_assist_poll_now = true;
}

static void parse_geometry_fields(const cJSON *geom,
                                  char *camera, size_t camera_n,
                                  int *image_w, int *image_h,
                                  int *roi_x, int *roi_y, int *roi_w, int *roi_h,
                                  int *full_w, int *full_h,
                                  char *capture_area, size_t capture_area_n,
                                  char *binning, size_t binning_n,
                                  char *geometry_key, size_t key_n,
                                  char *coord_sys, size_t coord_n,
                                  int *coord_version)
{
    if (camera && camera_n) camera[0] = '\0';
    if (capture_area && capture_area_n) capture_area[0] = '\0';
    if (binning && binning_n) binning[0] = '\0';
    if (geometry_key && key_n) geometry_key[0] = '\0';
    if (coord_sys && coord_n) coord_sys[0] = '\0';
    if (image_w) *image_w = 0;
    if (image_h) *image_h = 0;
    if (roi_x) *roi_x = 0;
    if (roi_y) *roi_y = 0;
    if (roi_w) *roi_w = 0;
    if (roi_h) *roi_h = 0;
    if (full_w) *full_w = 0;
    if (full_h) *full_h = 0;
    if (coord_version) *coord_version = 0;
    if (!cJSON_IsObject(geom)) {
        return;
    }
    json_copy_string(geom, "camera_identity", camera, camera_n);
    const cJSON *iw = cJSON_GetObjectItem(geom, "image_width");
    const cJSON *ih = cJSON_GetObjectItem(geom, "image_height");
    if (cJSON_IsNumber(iw) && image_w) *image_w = iw->valueint;
    if (cJSON_IsNumber(ih) && image_h) *image_h = ih->valueint;
    const cJSON *roi = cJSON_GetObjectItem(geom, "roi");
    if (cJSON_IsObject(roi)) {
        const cJSON *v;
        v = cJSON_GetObjectItem(roi, "x"); if (cJSON_IsNumber(v) && roi_x) *roi_x = v->valueint;
        v = cJSON_GetObjectItem(roi, "y"); if (cJSON_IsNumber(v) && roi_y) *roi_y = v->valueint;
        v = cJSON_GetObjectItem(roi, "width"); if (cJSON_IsNumber(v) && roi_w) *roi_w = v->valueint;
        v = cJSON_GetObjectItem(roi, "height"); if (cJSON_IsNumber(v) && roi_h) *roi_h = v->valueint;
        v = cJSON_GetObjectItem(roi, "full_width"); if (cJSON_IsNumber(v) && full_w) *full_w = v->valueint;
        v = cJSON_GetObjectItem(roi, "full_height"); if (cJSON_IsNumber(v) && full_h) *full_h = v->valueint;
        v = cJSON_GetObjectItem(roi, "capture_area");
        if (cJSON_IsString(v) && v->valuestring && capture_area && capture_area_n) {
            snprintf(capture_area, capture_area_n, "%s", v->valuestring);
        }
    }
    json_copy_binning(geom, binning, binning_n);
    json_copy_string(geom, "geometry_key", geometry_key, key_n);
    json_copy_string(geom, "coordinate_system", coord_sys, coord_n);
    const cJSON *cv = cJSON_GetObjectItem(geom, "coordinate_version");
    if (cJSON_IsNumber(cv) && coord_version) *coord_version = cv->valueint;
}

static bool parse_angular_scale_result(const cJSON *result)
{
    static angular_scale_t parsed;
    memset(&parsed, 0, sizeof(parsed));
    parsed.parsed = cJSON_IsObject(result);
    if (parsed.parsed) {
        char state[24] = "";
        json_copy_string(result, "state", state, sizeof(state));
        if (strcmp(state, "SCALE_SOLVED") == 0) {
            parsed.state = ANG_SCALE_SOLVED;
        } else if (strcmp(state, "SCALE_CACHED") == 0) {
            parsed.state = ANG_SCALE_CACHED;
        } else if (strcmp(state, "SCALE_ESTIMATED") == 0) {
            parsed.state = ANG_SCALE_ESTIMATED;
        } else {
            parsed.state = ANG_SCALE_UNKNOWN;
        }
        parsed.estimated = cJSON_IsTrue(cJSON_GetObjectItem(result, "estimated"));
        parsed.cached = cJSON_IsTrue(cJSON_GetObjectItem(result, "cached"));
        const cJSON *ps = cJSON_GetObjectItem(result, "pixel_scale_arcsec_per_px");
        bool scale_ok = cJSON_IsNumber(ps) && isfinite((float)ps->valuedouble) &&
                        ps->valuedouble > 0.0;
        if (scale_ok) {
            parsed.pixel_scale_arcsec = (float)ps->valuedouble;
        }
        parsed.available = cJSON_IsTrue(cJSON_GetObjectItem(result, "available")) &&
                           scale_ok && parsed.state != ANG_SCALE_UNKNOWN;
        if (!parsed.available) {
            parsed.state = ANG_SCALE_UNKNOWN;
        }
        json_copy_string(result, "reason", parsed.reason, sizeof(parsed.reason));
        json_copy_string(result, "profile_id", parsed.profile_id, sizeof(parsed.profile_id));
        json_copy_string(result, "geometry_key", parsed.geometry_key, sizeof(parsed.geometry_key));
        const cJSON *frame = cJSON_GetObjectItem(result, "frame");
        if (cJSON_IsObject(frame)) {
            const cJSON *fw = cJSON_GetObjectItem(frame, "width");
            const cJSON *fh = cJSON_GetObjectItem(frame, "height");
            if (cJSON_IsNumber(fw)) parsed.frame_w = fw->valueint;
            if (cJSON_IsNumber(fh)) parsed.frame_h = fh->valueint;
        }
    } else {
        snprintf(parsed.reason, sizeof(parsed.reason), "invalid_response");
    }
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    parsed.generation = s_state.angular_scale.generation + 1;
    s_state.angular_scale = parsed;
    xSemaphoreGive(s_state_lock);
    return parsed.parsed;
}

static void refresh_angular_scale(void)
{
    if (!resp_bind(&s_angular_scale_resp, RESP_SLOT_ANGULAR_SCALE)) {
        return;
    }
    if (!usb_link_has_secret()) {
        return;
    }
    if (!gateway_command("optics.angular_scale", "{}", &s_angular_scale_resp, OPTICS_TIMEOUT_MS)) {
        /* Keep the last verified local scale across transient host/USB
         * failures; it is never treated as fresh sky coordinates. */
        return;
    }
    cJSON *root = cJSON_Parse(s_angular_scale_resp.body);
    const cJSON *result = root ? result_of(root) : NULL;
    parse_angular_scale_result(result);
    if (root) {
        cJSON_Delete(root);
    }
}

static bool parse_optics_result(const cJSON *result)
{
    if (!cJSON_IsObject(result)) {
        return false;
    }
    static optics_profile_t parsed[FINDER_OPTICS_MAX_PROFILES];
    static optics_status_t status;
    memset(parsed, 0, sizeof(parsed));
    memset(&status, 0, sizeof(status));
    json_copy_string(result, "active_profile_id", status.active_id, sizeof(status.active_id));
    const cJSON *profiles = cJSON_GetObjectItem(result, "profiles");
    int count = 0;
    if (cJSON_IsArray(profiles)) {
        int n = cJSON_GetArraySize(profiles);
        for (int i = 0; i < n && count < FINDER_OPTICS_MAX_PROFILES; i++) {
            const cJSON *item = cJSON_GetArrayItem(profiles, i);
            if (!cJSON_IsObject(item)) {
                continue;
            }
            optics_profile_t *p = &parsed[count];
            json_copy_string(item, "id", p->id, sizeof(p->id));
            json_copy_string(item, "name", p->name, sizeof(p->name));
            if (p->id[0] == '\0' || p->name[0] == '\0') {
                continue;
            }
            p->calibrated = cJSON_IsTrue(cJSON_GetObjectItem(item, "calibrated"));
            json_copy_string(item, "state", p->state, sizeof(p->state));
            json_copy_string(item, "reason", p->reason, sizeof(p->reason));
            json_copy_string(item, "message", p->message, sizeof(p->message));
            p->active_point_valid = json_copy_point(item, "active_point", &p->active_x, &p->active_y);
            p->stored_point_valid = json_copy_point(item, "stored_point", &p->stored_x, &p->stored_y);
            json_copy_string(item, "calibrated_at_utc", p->calibrated_at, sizeof(p->calibrated_at));
            parse_geometry_fields(item,
                                  p->camera, sizeof(p->camera),
                                  &p->image_w, &p->image_h,
                                  &p->roi_x, &p->roi_y, &p->roi_w, &p->roi_h,
                                  &p->full_w, &p->full_h,
                                  p->capture_area, sizeof(p->capture_area),
                                  p->binning, sizeof(p->binning),
                                  p->geometry_key, sizeof(p->geometry_key),
                                  p->coord_sys, sizeof(p->coord_sys),
                                  &p->coord_version);
            count++;
        }
    }
    status.count = count;
    status.active_index = -1;
    for (int i = 0; i < count; i++) {
        if (strcmp(parsed[i].id, status.active_id) == 0) {
            status.active_index = i;
            break;
        }
    }
    if (status.active_index >= 0) {
        const optics_profile_t *a = &parsed[status.active_index];
        snprintf(status.active_name, sizeof(status.active_name), "%s", a->name);
        snprintf(status.active_state, sizeof(status.active_state), "%s", a->state);
        snprintf(status.active_reason, sizeof(status.active_reason), "%s", a->reason);
        snprintf(status.active_message, sizeof(status.active_message), "%s", a->message);
        status.active_point_valid = a->active_point_valid;
        status.active_x = a->active_x;
        status.active_y = a->active_y;
    }
    const cJSON *geom = cJSON_GetObjectItem(result, "current_geometry");
    if (cJSON_IsObject(geom)) {
        parse_geometry_fields(geom,
                              status.camera, sizeof(status.camera),
                              &status.current_w, &status.current_h,
                              &status.roi_x, &status.roi_y, &status.roi_w, &status.roi_h,
                              &status.full_w, &status.full_h,
                              status.capture_area, sizeof(status.capture_area),
                              status.binning, sizeof(status.binning),
                              status.geometry_key, sizeof(status.geometry_key),
                              status.coord_sys, sizeof(status.coord_sys),
                              &status.coord_version);
        status.have_current_geometry = status.current_w > 0 && status.current_h > 0 &&
                                       status.geometry_key[0] != '\0';
    }
    json_copy_string(result, "load_error", status.error, sizeof(status.error));
    if (cJSON_IsTrue(cJSON_GetObjectItem(result, "future_schema"))) {
        snprintf(status.error, sizeof(status.error), "unsupported_schema_version");
    }
    status.parsed = count > 0;
    if (!status.parsed) {
        return false;
    }

    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    uint32_t keep_done_seq = s_state.optics.done_seq;
    int keep_done_op = s_state.optics.done_op;
    bool keep_done_ok = s_state.optics.done_ok;
    char keep_done_msg[FINDER_OPTICS_MESSAGE_MAX];
    memcpy(keep_done_msg, s_state.optics.done_message, sizeof(keep_done_msg));
    bool optics_changed = !s_state.optics.parsed ||
                          strcmp(s_state.optics.active_id, status.active_id) != 0 ||
                          strcmp(s_state.optics.active_state, status.active_state) != 0 ||
                          strcmp(s_state.optics.geometry_key, status.geometry_key) != 0 ||
                          s_state.optics.active_point_valid != status.active_point_valid ||
                          fabsf(s_state.optics.active_x - status.active_x) > 0.01f ||
                          fabsf(s_state.optics.active_y - status.active_y) > 0.01f;
    if (s_state.lock.active && optics_changed) {
        /* Profile/axis/geometry change invalidates old target position. */
        lock_clear_position_locked(&s_state.lock);
    }
    memcpy(s_optics_profiles, parsed, sizeof(parsed));
    status.generation = s_state.optics.generation + 1;
    s_state.optics = status;
    s_state.optics.done_seq = keep_done_seq;
    s_state.optics.done_op = keep_done_op;
    s_state.optics.done_ok = keep_done_ok;
    memcpy(s_state.optics.done_message, keep_done_msg, sizeof(keep_done_msg));
    xSemaphoreGive(s_state_lock);
    return true;
}

static void refresh_optics_profiles(void)
{
    if (!resp_bind(&s_optics_resp, RESP_SLOT_OPTICS_PROFILES)) {
        return;
    }
    if (!usb_link_has_secret()) {
        return;
    }
    if (!gateway_command("optics.profiles", "{}", &s_optics_resp, OPTICS_TIMEOUT_MS)) {
        char err[64];
        char msg[64];
        if (s_optics_resp.status == 0) {
            snprintf(msg, sizeof(msg), "Profiles: no reply");
        } else {
            snprintf(msg, sizeof(msg), "Profiles: %.48s",
                     error_message_from(&s_optics_resp, err, sizeof(err)));
        }
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        snprintf(s_state.optics.error, sizeof(s_state.optics.error), "%s", msg);
        xSemaphoreGive(s_state_lock);
        return;
    }
    cJSON *root = cJSON_Parse(s_optics_resp.body);
    const cJSON *result = root ? result_of(root) : NULL;
    bool ok = parse_optics_result(result);
    if (!ok) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        if (!s_state.optics.parsed) {
            snprintf(s_state.optics.error, sizeof(s_state.optics.error),
                     "Profiles: invalid response");
        }
        xSemaphoreGive(s_state_lock);
    }
    if (root) {
        cJSON_Delete(root);
    }
}

static void optics_handle_request(void)
{
    optics_request_t req;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    req = s_optics_req;
    xSemaphoreGive(s_state_lock);
    if (!req.inflight) {
        return;
    }
    char params[256];
    const char *command = NULL;
    switch (req.op) {
    case OPTICS_OP_SAVE:
        command = "optics.calibration.save";
        snprintf(params, sizeof(params),
                 "{\"profile_id\":\"%s\",\"point\":{\"x\":%.3f,\"y\":%.3f},\"geometry_key\":\"%s\"}",
                 req.profile_id, (double)req.x, (double)req.y, req.geometry_key);
        break;
    case OPTICS_OP_RESET:
        command = "optics.calibration.reset";
        snprintf(params, sizeof(params), "{\"profile_id\":\"%s\"}", req.profile_id);
        break;
    case OPTICS_OP_SELECT:
        command = "optics.profile.select";
        snprintf(params, sizeof(params), "{\"profile_id\":\"%s\"}", req.profile_id);
        break;
    default:
        return;
    }
    static link_response_t resp;
    if (!resp_bind(&resp, RESP_SLOT_OPTICS_OP)) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        s_optics_req.inflight = false;
        s_state.optics.done_seq = req.seq;
        s_state.optics.done_op = req.op;
        s_state.optics.done_ok = false;
        snprintf(s_state.optics.done_message, sizeof(s_state.optics.done_message),
                 "Internal memory error");
        xSemaphoreGive(s_state_lock);
        return;
    }
    bool ok = false;
    char message[FINDER_OPTICS_MESSAGE_MAX];
    message[0] = '\0';
    if (gateway_command(command, params, &resp, OPTICS_TIMEOUT_MS)) {
        cJSON *root = cJSON_Parse(resp.body);
        const cJSON *result = root ? result_of(root) : NULL;
        if (parse_optics_result(result)) {
            ok = true;
            char active_name[FINDER_OPTICS_NAME_MAX] = "";
            xSemaphoreTake(s_state_lock, portMAX_DELAY);
            snprintf(active_name, sizeof(active_name), "%s", s_state.optics.active_name);
            xSemaphoreGive(s_state_lock);
            if (req.op == OPTICS_OP_SAVE) {
                snprintf(message, sizeof(message), "Alignment saved: %.64s", active_name);
            } else if (req.op == OPTICS_OP_RESET) {
                snprintf(message, sizeof(message), "Alignment reset: %.64s", active_name);
            } else {
                snprintf(message, sizeof(message), "Profile: %.64s", active_name);
            }
        } else {
            snprintf(message, sizeof(message), "Invalid optics response");
        }
        if (root) {
            cJSON_Delete(root);
        }
    } else {
        char err[64];
        error_message_from(&resp, err, sizeof(err));
        snprintf(message, sizeof(message), "%.95s", err);
        if (req.op == OPTICS_OP_SAVE || req.op == OPTICS_OP_SELECT ||
            req.op == OPTICS_OP_RESET) {
            refresh_optics_profiles();
            refresh_angular_scale();
        }
    }
    if (ok) {
        refresh_angular_scale();
    }
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    s_optics_req.inflight = false;
    s_state.optics.done_seq = req.seq;
    s_state.optics.done_op = req.op;
    s_state.optics.done_ok = ok;
    snprintf(s_state.optics.done_message, sizeof(s_state.optics.done_message), "%s", message);
    xSemaphoreGive(s_state_lock);
}

/* ---------- worker: commands ---------- */

static void format_exp_value(char *buf, size_t n, float ms);
static void format_gain_value(char *buf, size_t n, float value);

static void handle_command(ui_cmd_t *cmd, usb_link_perf_t *out_perf)
{
    if (out_perf != NULL) {
        memset(out_perf, 0, sizeof(*out_perf));
    }
    static link_response_t resp;
    if (!resp_bind_command(&resp)) {
        state_set_message("Internal memory error");
        return;
    }
    char params[128];
    char message[96];
    switch (cmd->kind) {
    case CMD_SET_EXP: {
        if (cmd->gen != s_exp_req_gen) {
            break;   /* a newer preset tap superseded this request */
        }
        float value;
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        if (cmd->index >= s_state.exp_n) {
            xSemaphoreGive(s_state_lock);
            return;
        }
        value = s_state.exp_vals[cmd->index];
        xSemaphoreGive(s_state_lock);
        snprintf(params, sizeof(params), "{\"name\":\"Exposure\",\"value\":%.4f}", value);
        if (cmd->gen == s_exp_req_gen) {
            state_set_message("Setting exposure...");
        }
        esp_err_t link_err = ESP_OK;
        bool ok = gateway_command_result("camera.set", params, &resp,
                                         CAMERA_SET_TIMEOUT_MS, &link_err,
                                         out_perf);
        if (ok) {
            cJSON *root = cJSON_Parse(resp.body);
            const cJSON *result = root ? result_of(root) : NULL;
            if (cmd->gen == s_exp_req_gen) {
                /* Apply only the real camera readback, never an optimistic value.
                 * A newer tap bumps s_exp_req_gen so late responses are dropped. */
                bool parsed_now = parse_camera_result(result);
                if (parsed_now) {
                    camera_post_snapshot_service();
                }
                bool have_readback = parsed_now || refresh_camera();
                xSemaphoreTake(s_state_lock, portMAX_DELAY);
                float confirmed = s_state.exp_value;
                bool avail = s_state.exp_avail;
                xSemaphoreGive(s_state_lock);
                if (have_readback && avail) {
                    char val[32];
                    format_exp_value(val, sizeof(val), confirmed);
                    snprintf(message, sizeof(message), "Exposure %s", val);
                    state_set_message(message);
                } else {
                    state_set_message("Exposure sent (no readback)");
                }
            }
            if (root) {
                cJSON_Delete(root);
            }
        } else if (cmd->gen == s_exp_req_gen) {
            if (link_err != ESP_OK) {
                /* R09: a timed-out/partial send may have reached SharpCap.
                 * Reconcile with one read-only camera.get; never resend the
                 * write automatically and never claim the requested value. */
                bool reconciled = refresh_camera();
                xSemaphoreTake(s_state_lock, portMAX_DELAY);
                float confirmed = s_state.exp_value;
                bool avail = s_state.exp_avail;
                xSemaphoreGive(s_state_lock);
                if (reconciled && avail) {
                    char val[32];
                    format_exp_value(val, sizeof(val), confirmed);
                    snprintf(message, sizeof(message),
                             "Exposure unconfirmed; SharpCap shows %s", val);
                } else {
                    snprintf(message, sizeof(message),
                             "Exposure unconfirmed; check SharpCap");
                }
                state_set_message(message);
            } else {
                state_set_message(error_message_from(&resp, message, sizeof(message)));
            }
        }
        break;
    }
    case CMD_SET_GAIN: {
        if (cmd->gen != s_gain_req_gen) {
            break;   /* a newer preset tap superseded this request */
        }
        float value;
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        if (cmd->index >= s_state.gain_n) {
            xSemaphoreGive(s_state_lock);
            return;
        }
        value = s_state.gain_vals[cmd->index];
        xSemaphoreGive(s_state_lock);
        snprintf(params, sizeof(params), "{\"name\":\"Gain\",\"value\":%.2f}", value);
        if (cmd->gen == s_gain_req_gen) {
            state_set_message("Setting gain...");
        }
        esp_err_t link_err = ESP_OK;
        bool ok = gateway_command_result("camera.set", params, &resp,
                                         CAMERA_SET_TIMEOUT_MS, &link_err,
                                         out_perf);
        if (ok) {
            cJSON *root = cJSON_Parse(resp.body);
            const cJSON *result = root ? result_of(root) : NULL;
            if (cmd->gen == s_gain_req_gen) {
                bool parsed_now = parse_camera_result(result);
                if (parsed_now) {
                    camera_post_snapshot_service();
                }
                bool have_readback = parsed_now || refresh_camera();
                xSemaphoreTake(s_state_lock, portMAX_DELAY);
                float confirmed = s_state.gain_value;
                bool avail = s_state.gain_avail;
                xSemaphoreGive(s_state_lock);
                if (have_readback && avail) {
                    char gval[24];
                    format_gain_value(gval, sizeof(gval), confirmed);
                    snprintf(message, sizeof(message), "Gain %s", gval);
                    state_set_message(message);
                } else {
                    state_set_message("Gain sent (no readback)");
                }
            }
            if (root) {
                cJSON_Delete(root);
            }
        } else if (cmd->gen == s_gain_req_gen) {
            if (link_err != ESP_OK) {
                /* R09: reconcile actual readback after an uncertain send. */
                bool reconciled = refresh_camera();
                xSemaphoreTake(s_state_lock, portMAX_DELAY);
                float confirmed = s_state.gain_value;
                bool avail = s_state.gain_avail;
                xSemaphoreGive(s_state_lock);
                if (reconciled && avail) {
                    char gval[24];
                    format_gain_value(gval, sizeof(gval), confirmed);
                    snprintf(message, sizeof(message),
                             "Gain unconfirmed; SharpCap shows %s", gval);
                } else {
                    snprintf(message, sizeof(message),
                             "Gain unconfirmed; check SharpCap");
                }
                state_set_message(message);
            } else {
                state_set_message(error_message_from(&resp, message, sizeof(message)));
            }
        }
        break;
    }
    case CMD_SOLVE: {
#if FINDER_SIM_STOP_ENABLED
        sync_ui_invalidate_external("new_solve");
#endif
        bool assist_busy;
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        assist_busy = s_state.assist_active;
        xSemaphoreGive(s_state_lock);
        if (assist_busy) {
            state_set_message("Wait for Solve Assist to finish");
            break;
        }
        /* Invalidate any in-flight overlay response before starting a new
         * solve so old labels can never be re-applied afterwards. */
        s_overlay_epoch++;
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        s_state.solving = true;
        s_state.overlay_valid = false;
        s_state.target_n = 0;
        s_state.solve_done_ms = 0;
        if (s_state.lock.active) {
            lock_clear_position_locked(&s_state.lock);
        }
        s_state.solution_state = SOLVE_VAL_SOLVING;
        s_state.validity_seen = true;
        s_state.solution_reason[0] = '\0';
        s_state.solution_age_known = false;
        s_state.field_motion_verified = false;
        strncpy(s_state.solve_text, "Solving...", sizeof(s_state.solve_text) - 1);
        xSemaphoreGive(s_state_lock);
        state_set_message("Solving...");
        if (gateway_command("annotation.identify.start", "{}", &resp, SOLVE_START_TIMEOUT_MS)) {
            cJSON *root = cJSON_Parse(resp.body);
            const cJSON *result = root ? result_of(root) : NULL;
            const cJSON *job = result ? cJSON_GetObjectItem(result, "job_id") : NULL;
            if (cJSON_IsString(job)) {
                snprintf(s_solve_job, sizeof(s_solve_job), "%s", job->valuestring);
            } else {
                s_solve_job[0] = '\0';
            }
            if (root) {
                cJSON_Delete(root);
            }
        } else {
            const char *err = error_message_from(&resp, message, sizeof(message));
            xSemaphoreTake(s_state_lock, portMAX_DELAY);
            s_state.solving = false;
            s_state.solution_state = SOLVE_VAL_FAILED;
            strncpy(s_state.solve_text, "Solve failed", sizeof(s_state.solve_text) - 1);
            s_state.solution_reason[0] = '\0';
            xSemaphoreGive(s_state_lock);
            state_set_message(err);
        }
        break;
    }
    case CMD_SOLVE_ASSIST_OPEN:
        s_assist_poll_now = true;
        poll_solve_assist_once();
        break;
    case CMD_SOLVE_ASSIST_START:
#if FINDER_SIM_STOP_ENABLED
        sync_ui_invalidate_external("new_solve");
#endif
        solve_assist_send_start(cmd->index);
        break;
    case CMD_SOLVE_ASSIST_CANCEL:
        solve_assist_send_cancel();
        break;
    case CMD_OVERLAY_TOGGLE: {
        bool enabled;
        bool show_prompt = false;
        uint8_t st = SOLVE_VAL_NO_SOLUTION;
        char reason[40] = "";
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        enabled = !s_state.overlay_enabled;
        s_state.overlay_enabled = enabled;
        if (!enabled) {
            s_state.overlay_valid = false;
            s_state.target_n = 0;
        } else if (s_state.validity_seen && s_state.solution_state != SOLVE_VAL_FRESH) {
            show_prompt = true;
            st = s_state.solution_state;
            snprintf(reason, sizeof(reason), "%s", s_state.solution_reason);
        }
        xSemaphoreGive(s_state_lock);
        if (!enabled) {
            state_set_message("Overlay off");
        } else if (show_prompt) {
            /* Never imply that turning overlay on makes stale positions valid. */
            state_set_message(solution_prompt(st, reason));
        } else {
            state_set_message("Overlay on");
        }
        break;
    }
    case CMD_OPTICS_REFRESH:
        refresh_optics_profiles();
        refresh_angular_scale();
        break;
    case CMD_OPTICS_OP:
        optics_handle_request();
        break;
    case CMD_CAMERA_LIST:
        s_camera_list_refresh_now = false;
        camera_begin_list_request();
        if (usb_link_state() == LINK_STATE_PAIRED) {
            refresh_camera();
            refresh_mount_status();
        }
        break;
    case CMD_CAMERA_CONFIRM: {
        uint32_t open_seq = 0;
        bool ok;
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        ok = finder_camera_confirm_open(&s_camera_model, &open_seq);
        if (!ok) {
            snprintf(message, sizeof(message), "%s",
                     s_camera_model.note[0] != '\0' ? s_camera_model.note
                                                      : "Camera list changed; refresh");
            finder_camera_cancel_confirm(&s_camera_model);
        }
        xSemaphoreGive(s_state_lock);
        if (ok) {
#if FINDER_SIM_STOP_ENABLED
            sync_ui_invalidate_external("camera_changed");
#endif
            camera_perform_open(open_seq);
        } else {
            state_set_message(message);
        }
        break;
    }
    case CMD_CAMERA_RETRY:
        camera_retry_open();
        break;
    case CMD_CAMERA_ABORT:
        camera_abort_attempt();
        break;
#if FINDER_SIM_STOP_ENABLED
    case CMD_SYNC_START:
        sync_cmd_start();
        break;
    case CMD_SYNC_CONFIRM:
        sync_cmd_confirm();
        break;
    case CMD_SYNC_CANCEL:
        sync_cmd_cancel();
        break;
#endif
    case CMD_MAG_DOWN:
    case CMD_MAG_UP: {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        s_state.mag_limit += (cmd->kind == CMD_MAG_UP) ? 1.0f : -1.0f;
        if (s_state.mag_limit > FINDER_MAG_MAX) s_state.mag_limit = FINDER_MAG_MAX;
        if (s_state.mag_limit < FINDER_MAG_MIN) s_state.mag_limit = FINDER_MAG_MIN;
        s_state.overlay_valid = false;
        xSemaphoreGive(s_state_lock);
        break;
    }
    default:
        break;
    }
}

#if FINDER_SIM_STOP_ENABLED
/* ---- Phase 15R1 SIM-only key-scan task --------------------------------
 * update_ui runs every UI_TICK_MS (40 ms) but the LVGL adapter samples the
 * raw touch snapshot about every 15 ms and replaces it on each sample, so a
 * short tap can read 0 -> 1 -> 0 entirely between two update_ui ticks.  This
 * task polls the same raw snapshot every STOP_SCAN_PERIOD_MS and only
 * REMEMBERS fresh press edges (position + lv_tick + page generation) for
 * update_ui to judge; it never writes USB, never triggers STOP and never
 * touches LVGL objects (no rendering, no shared state lock, no BSP call in
 * any callback).  It is compiled and started only in SIM builds. */
#define STOP_SCAN_PERIOD_MS     5
#define STOP_SCAN_STALL_MS      1000
#define STOP_SCAN_STATUS_FRESH_MS 600   /* within two UI ticks (40 ms each) */

static volatile uint32_t s_stop_scan_presses = 0;
static int s_stop_scan_prev_count = 0;
static uint32_t s_stop_scan_prev_tick = 0;
static uint32_t s_stop_scan_prev_gen = 0;
static uint32_t s_stop_scan_tap_tick = 0;
static uint32_t s_stop_scan_tap_gen = 0;
static bool s_stop_scan_tap_valid = false;
static uint32_t s_stop_scan_status_tick = 0;
static uint32_t s_stop_scan_status_gen = 0;
static uint32_t s_stop_scan_status_bits = 0;
static bool s_stop_scan_status_valid = false;

static void stop_scan_drop_stale(uint32_t gen)
{
    if (gen != s_stop_scan_prev_gen) {
        s_stop_scan_prev_count = 0;
        s_stop_scan_prev_gen = gen;
        s_stop_scan_tap_valid = false;
        s_stop_scan_status_valid = false;
        s_stop_scan_status_bits = 0;
    }
}

static void stop_scan_note_press(int x, int y, uint32_t now, uint32_t gen)
{
    g_stop_in.x = FINDER_STOP_BTN_X;
    g_stop_in.y = FINDER_STOP_BTN_Y;
    g_stop_in.w = FINDER_STOP_BTN_W;
    g_stop_in.h = FINDER_STOP_BTN_H;
    if (g_stop_view_valid && g_stop_view.hit_enabled &&
        finder_stop_hit_test(&g_stop_in, x, y)) {
        s_stop_scan_tap_tick = now;
        s_stop_scan_tap_gen = gen;
        s_stop_scan_tap_valid = true;
        return;
    }
    /* EXP/GAIN are children of the status strip, which the SIM layout moves
     * to screen y 84..136 (FINDER_STOP_SHIFT_Y); raw touch is screen space. */
    if (!g_immersive &&
        y >= FINDER_STOP_SHIFT_Y + FINDER_STATUS_BTN_Y &&
        y < FINDER_STOP_SHIFT_Y + FINDER_STATUS_BTN_Y + FINDER_STATUS_BTN_H) {
        uint32_t bit = 0;
        if (x >= FINDER_EXP_BTN_X && x < FINDER_EXP_BTN_X + FINDER_EXP_BTN_W) {
            bit = 1u;
        } else if (x >= FINDER_GAIN_BTN_X && x < FINDER_GAIN_BTN_X + FINDER_GAIN_BTN_W) {
            bit = 2u;
        }
        if (bit != 0) {
            s_stop_scan_status_bits |= bit;
            s_stop_scan_status_tick = now;
            s_stop_scan_status_gen = gen;
            s_stop_scan_status_valid = true;
        }
    }
}

static void stop_scan_tick(void *arg)
{
    (void)arg;
    while (true) {
        vTaskDelay(pdMS_TO_TICKS(STOP_SCAN_PERIOD_MS));
        uint32_t gen = s_stop_touch_gen;
        uint32_t now = lv_tick_get();
        int count = bsp_touch_raw_count();
        /* Defensive: a contact count frozen for STOP_SCAN_STALL_MS with no
         * change means the snapshot went stale; forget it. */
        if (s_stop_scan_prev_count > 0 && count == s_stop_scan_prev_count &&
            (now - s_stop_scan_prev_tick) >= STOP_SCAN_STALL_MS) {
            s_stop_scan_prev_count = 0;
        }
        if (!g_screen_on || g_wake_swallow || g_stop_layout_pending ||
            g_stop_apply_pending || g_stop_view_hold ||
            !g_stop_view_valid || !g_stop_view.hit_enabled) {
            /* Black, wake contact or page switch in progress: no hit. */
            s_stop_scan_prev_count = 0;
            s_stop_scan_prev_gen = gen;
            s_stop_scan_tap_valid = false;
            s_stop_scan_status_valid = false;
            s_stop_scan_status_bits = 0;
            s_stop_scan_prev_tick = now;
            continue;
        }
        stop_scan_drop_stale(gen);
        if (count <= 0) {
            s_stop_scan_prev_count = 0;
        } else {
            int prev = s_stop_scan_prev_count;
            if (prev < 0) prev = 0;
            if (prev > count) prev = count;
            for (int i = prev; i < count && i < FINDER_STOP_TOUCH_MAX; i++) {
                int x = 0, y = 0;
                if (!bsp_touch_raw_point(i, &x, &y)) {
                    continue;
                }
                stop_scan_note_press(x, y, now, gen);
            }
            s_stop_scan_prev_count = count;
            s_stop_scan_presses++;
        }
        s_stop_scan_prev_tick = now;
    }
}

static void stop_scan_consume(void)
{
    s_stop_scan_tap_valid = false;
    s_stop_scan_status_valid = false;
    s_stop_scan_status_bits = 0;
}

/* Page switch (sleep, wake, modal change, layout request): drop remembered
 * press edges of the previous page and restart edge detection: a finger
 * already down on the new page (e.g. the wake contact) can only latch. */
static void stop_scan_reset_edges(void)
{
    s_stop_scan_prev_count = 0;
    stop_scan_consume();
}

static void stop_page_generation_bump(void)
{
    s_stop_touch_gen++;
    stop_scan_consume();
}

static bool stop_scan_take_stop_tap(uint32_t page_gen)
{
    if (!s_stop_scan_tap_valid || s_stop_scan_tap_gen != page_gen) {
        return false;
    }
    s_stop_scan_tap_valid = false;
    return true;
}

static uint32_t stop_scan_take_status_mask(uint32_t page_gen)
{
    if (!s_stop_scan_status_valid || s_stop_scan_status_gen != page_gen) {
        s_stop_scan_status_valid = false;
        s_stop_scan_status_bits = 0;
        return 0;
    }
    s_stop_scan_status_valid = false;
    uint32_t bits = s_stop_scan_status_bits;
    s_stop_scan_status_bits = 0;
    if (bits == 0 ||
        (uint32_t)(lv_tick_get() - s_stop_scan_status_tick) >
            STOP_SCAN_STATUS_FRESH_MS) {
        return 0;
    }
    return bits;
}
#endif

static void cmd_task(void *arg)
{
    (void)arg;
    bool was_paired = false;
    TickType_t last_camera = 0;
    TickType_t last_mount = 0;
    TickType_t last_camera_list = 0;
    TickType_t last_reconcile = 0;
    TickType_t last_overlay = 0;
    TickType_t last_solve_poll = 0;
    TickType_t last_assist_poll = 0;
    TickType_t last_optics = 0;
    TickType_t last_diag = 0;
    int64_t last_rx_seen = 0;
    bool was_assist_active = false;
#if FINDER_PERF_DIAG_ENABLED
    if (s_perf_cmd == NULL) {
        s_perf_cmd = heap_caps_calloc(1, sizeof(*s_perf_cmd),
                                      MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    }
    if (s_perf_cmd == NULL) {
        finder_health_mark_failed(FINDER_RES_DIAG_PERF);
        finder_health_note_alloc_failure();
        ESP_LOGW(FINDER_TAG_PERF, "diagnostic perf buffer unavailable; cmd perf disabled");
    }
    perf_cmd_reset(s_perf_cmd, esp_timer_get_time());
#endif
    finder_health_set_ready(FINDER_RES_CMD_TASK, true);
    ui_cmd_t cmd;
    while (true) {
#if FINDER_PERF_DIAG_ENABLED
        s_perf_cmd_stack = uxTaskGetStackHighWaterMark(NULL);
        perf_cmd_maybe_report(s_perf_cmd, esp_timer_get_time());
#endif
        bool paired = usb_link_state() == LINK_STATE_PAIRED;
        if (paired != was_paired) {
            was_paired = paired;
            xSemaphoreTake(s_state_lock, portMAX_DELAY);
            s_state.paired = paired;
            xSemaphoreGive(s_state_lock);
            target_lock_link_changed(paired);
            if (paired) {
                last_camera = 0;
                last_mount = 0;
                last_camera_list = 0;
                last_reconcile = 0;
                s_camera_reconcile_attempts = 0;
                s_camera_list_refresh_now = true;
                last_overlay = 0;
                last_assist_poll = 0;
                last_optics = 0;
                last_diag = 0;
                s_diag_unsupported = false;
                s_diag_refresh_now = true;
                s_assist_poll_now = true;   /* adopt/query transaction after reconnect */
            } else {
                /* Link lost: keep no host/preview state that could later be
                 * mistaken for current evidence. */
                xSemaphoreTake(s_state_lock, portMAX_DELAY);
                finder_diag_host_clear(&s_diag_host);
                finder_pv_reset(&s_pv_health);
                s_state.mount_poll_ok = false;
                s_state.mount_state = FINDER_MOUNT_UNKNOWN;
                xSemaphoreGive(s_state_lock);
#if FINDER_SIM_STOP_ENABLED
                sync_ui_link_lost();
#endif
                validity_clear_on_link_loss();
                s_camera_reconcile_attempts = 0;
                last_reconcile = 0;
            }
        }
        if (paired) {
            /* Cheap board-side expiry check runs every loop iteration, even
             * while user commands or slow housekeeping are pending. */
            check_validity_expiry();
        }
        /* USB transport silence gap (unplug/replug, ESP32 or relay restart):
         * when traffic resumes after a real gap, discard stale host state and
         * re-query diagnostics immediately. */
        {
            int64_t rx_now = usb_link_last_rx_ms();
            if (rx_now > last_rx_seen) {
                if (last_rx_seen > 0 && (rx_now - last_rx_seen) > FINDER_DIAG_USB_SILENCE_MS) {
                    xSemaphoreTake(s_state_lock, portMAX_DELAY);
                    finder_diag_host_clear(&s_diag_host);
                    finder_pv_reset(&s_pv_health);
                    xSemaphoreGive(s_state_lock);
                    s_diag_refresh_now = true;
                    last_diag = 0;
                }
                last_rx_seen = rx_now;
            }
        }
        if (xQueueReceive(s_cmd_queue, &cmd, pdMS_TO_TICKS(CMD_QUEUE_WAIT_MS)) == pdTRUE) {
#if FINDER_PERF_DIAG_ENABLED
            int64_t perf_now_us = esp_timer_get_time();
            int64_t perf_wait_us = cmd.queued_us > 0 ? perf_now_us - cmd.queued_us : 0;
            int64_t perf_exec_start_us = perf_now_us;
            usb_link_perf_t perf_link_cmd;
            memset(&perf_link_cmd, 0, sizeof(perf_link_cmd));
#endif
#if FINDER_PERF_DIAG_ENABLED
            handle_command(&cmd, &perf_link_cmd);
#else
            handle_command(&cmd, NULL);
#endif
#if FINDER_PERF_DIAG_ENABLED
            int64_t perf_exec_end_us = esp_timer_get_time();
            perf_cmd_note_command(s_perf_cmd, perf_wait_us,
                                  perf_exec_end_us - perf_exec_start_us);
            perf_cmd_note_link_wait(s_perf_cmd, perf_link_cmd.lock_wait_us);
            perf_cmd_note_link_stages(s_perf_cmd, &perf_link_cmd);
            perf_cmd_note_record(s_perf_cmd, &perf_link_cmd, perf_wait_us,
                                 cmd.kind, perf_link_cmd.ok != 0);
            ESP_LOGI(FINDER_TAG_PERF,
                     "cmd kind=%u wait=%lldms exec=%lldms seq=%u valid=%u ok=%u "
                     "send=%lldms first=%lldms rx=%lldms cobs=%lldms crc=%lldms hmac=%lldms total=%lldms",
                     (unsigned)cmd.kind, (long long)(perf_wait_us / 1000),
                     (long long)((perf_exec_end_us - perf_exec_start_us) / 1000),
                     (unsigned)perf_link_cmd.seq, (unsigned)perf_link_cmd.valid,
                     (unsigned)perf_link_cmd.ok,
                     (long long)(perf_link_cmd.send_us / 1000),
                     (long long)(perf_link_cmd.first_rx_us / 1000),
                     (long long)(perf_link_cmd.rx_complete_us / 1000),
                     (long long)(perf_link_cmd.cobs_us / 1000),
                     (long long)(perf_link_cmd.crc_us / 1000),
                     (long long)(perf_link_cmd.hmac_us / 1000),
                     (long long)(perf_link_cmd.total_us / 1000));
#endif
            if (cmd.kind == CMD_SET_EXP || cmd.kind == CMD_SET_GAIN) {
                /* camera.set already returned a fresh snapshot (or the handler
                 * fell back to camera.get); do not issue a second camera.get
                 * that would delay the next tap. */
                last_camera = xTaskGetTickCount();
            }
            if (cmd.kind == CMD_CAMERA_LIST) {
                last_camera_list = xTaskGetTickCount();
                last_camera = xTaskGetTickCount();
                last_mount = xTaskGetTickCount();
            } else if (cmd.kind == CMD_CAMERA_CONFIRM ||
                       cmd.kind == CMD_CAMERA_RETRY ||
                       cmd.kind == CMD_CAMERA_ABORT) {
                last_camera = xTaskGetTickCount();
                last_mount = xTaskGetTickCount();
                last_reconcile = xTaskGetTickCount();
                s_camera_reconcile_attempts = 0;
            }
            if (uxQueueMessagesWaiting(s_cmd_queue) == 0) {
                s_ui_pending = false;
            } else {
                continue;   /* process queued user commands before housekeeping */
            }
        }
        if (!paired) {
            continue;
        }
        if (uxQueueMessagesWaiting(s_cmd_queue) > 0) {
            continue;
        }
        TickType_t now = xTaskGetTickCount();
        bool assist_active;
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        assist_active = s_state.assist_active;
        xSemaphoreGive(s_state_lock);
        if (s_assist_poll_now ||
            (assist_active && (last_assist_poll == 0 ||
             (now - last_assist_poll) > pdMS_TO_TICKS(FINDER_ASSIST_POLL_MS)))) {
            last_assist_poll = now;
            s_assist_poll_now = false;
#if FINDER_PERF_DIAG_ENABLED
            int64_t perf_op_start_us = esp_timer_get_time();
#endif
            poll_solve_assist_once();
#if FINDER_PERF_DIAG_ENABLED
            perf_cmd_note_op(s_perf_cmd, PERF_OP_ASSIST, esp_timer_get_time() - perf_op_start_us);
#endif
            xSemaphoreTake(s_state_lock, portMAX_DELAY);
            assist_active = s_state.assist_active;
            xSemaphoreGive(s_state_lock);
        }
        if (was_assist_active && !assist_active) {
            /* Resume ordinary validity/overlay/lock refresh after the assist
             * transaction reaches a terminal state. */
            last_overlay = 0;
            last_solve_poll = 0;
            target_lock_force_recheck();
        }
        was_assist_active = assist_active;
#if FINDER_SIM_STOP_ENABLED
        if (usb_link_stop_active()) {
            /* STOP in flight: pause ordinary polling while Solve Assist
             * polling/restore above keeps running. */
            vTaskDelay(pdMS_TO_TICKS(40));
            continue;
        }
#endif

        /* ---- Phase 12B: camera list / startup hold / read-only mount ------ */
        finder_camera_phase_t cam_phase;
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        cam_phase = s_camera_model.phase;
        xSemaphoreGive(s_state_lock);
        bool cam_open_flow = cam_phase == FINDER_CAM_PHASE_OPEN_PENDING ||
                             cam_phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED ||
                             cam_phase == FINDER_CAM_PHASE_CAMERA_SELECTED ||
                             cam_phase == FINDER_CAM_PHASE_WAITING_FOR_FRAME;
        /* A frame can arrive after the worker's bounded first-frame wait
         * returned; still mark READY only on real new-frame evidence. */
        if (cam_phase == FINDER_CAM_PHASE_WAITING_FOR_FRAME &&
            s_preview_frame_seq != s_camera_wait_baseline && paired) {
            char done_name[FINDER_CAMERA_NAME_MAX] = "";
            char done_id[FINDER_CAMERA_ID_MAX] = "";
            bool have_done = false;
            xSemaphoreTake(s_state_lock, portMAX_DELAY);
            if (s_camera_model.phase == FINDER_CAM_PHASE_WAITING_FOR_FRAME) {
                snprintf(done_name, sizeof(done_name), "%s",
                         s_state.camera_actual_name);
                snprintf(done_id, sizeof(done_id), "%s", s_state.camera_device_id);
                have_done = s_state.camera_ok && s_state.camera_actual_known &&
                            done_name[0] != '\0';
                finder_camera_note_ready(&s_camera_model, done_name, done_id);
            }
            xSemaphoreGive(s_state_lock);
            if (have_done) {
                state_set_message("Camera ready");
                target_lock_force_recheck();
                refresh_optics_profiles();
                refresh_angular_scale();
            }
        }
        /* Reconnect/recovery: prioritize read-only camera.get verification
         * BEFORE mount/list housekeeping for a timed-out select. */
        if (cam_phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED &&
            s_camera_reconcile_attempts < CAMERA_RECONCILE_MAX &&
            (last_reconcile == 0 ||
             (now - last_reconcile) > pdMS_TO_TICKS(CAMERA_RECONCILE_MS))) {
            last_reconcile = now;
            s_camera_reconcile_attempts++;
#if FINDER_PERF_DIAG_ENABLED
            int64_t perf_op_start_us = esp_timer_get_time();
#endif
            camera_reconcile_unconfirmed_once();
#if FINDER_PERF_DIAG_ENABLED
            perf_cmd_note_op(s_perf_cmd, PERF_OP_CAMERA, esp_timer_get_time() - perf_op_start_us);
#endif
            xSemaphoreTake(s_state_lock, portMAX_DELAY);
            cam_phase = s_camera_model.phase;
            if (s_camera_model.phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED &&
                s_camera_reconcile_attempts >= CAMERA_RECONCILE_MAX) {
                snprintf(s_camera_model.note, sizeof(s_camera_model.note),
                         "Camera state unconfirmed; tap Retry or Cancel");
            }
            xSemaphoreGive(s_state_lock);
            cam_open_flow = cam_phase == FINDER_CAM_PHASE_OPEN_PENDING ||
                            cam_phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED ||
                            cam_phase == FINDER_CAM_PHASE_CAMERA_SELECTED ||
                            cam_phase == FINDER_CAM_PHASE_WAITING_FOR_FRAME;
        }
        bool cam_list_needed = cam_phase == FINDER_CAM_PHASE_NO_CAMERA ||
                               cam_phase == FINDER_CAM_PHASE_LIST_LOADING ||
                               cam_phase == FINDER_CAM_PHASE_LIST_READY;
        if (!cam_open_flow && cam_phase != FINDER_CAM_PHASE_OPEN_CONFIRM &&
            (s_camera_list_refresh_now || (cam_list_needed &&
             (last_camera_list == 0 ||
              (now - last_camera_list) > pdMS_TO_TICKS(CAMERA_LIST_REFRESH_MS))))) {
            s_camera_list_refresh_now = false;
            last_camera_list = now;
#if FINDER_PERF_DIAG_ENABLED
            int64_t perf_op_start_us = esp_timer_get_time();
#endif
            camera_begin_list_request();
#if FINDER_PERF_DIAG_ENABLED
            perf_cmd_note_op(s_perf_cmd, PERF_OP_CAMERA_LIST, esp_timer_get_time() - perf_op_start_us);
#endif
        }
        if (last_mount == 0 ||
            (now - last_mount) > pdMS_TO_TICKS(cam_open_flow ? MOUNT_STATUS_STARTUP_POLL_MS
                                                             : MOUNT_STATUS_POLL_MS)) {
            last_mount = now;
#if FINDER_PERF_DIAG_ENABLED
            int64_t perf_op_start_us = esp_timer_get_time();
#endif
            refresh_mount_status();
#if FINDER_PERF_DIAG_ENABLED
            perf_cmd_note_op(s_perf_cmd, PERF_OP_MOUNT, esp_timer_get_time() - perf_op_start_us);
#endif
        }
        if (s_diag_refresh_now || last_diag == 0 ||
            (now - last_diag) > pdMS_TO_TICKS(diag_poll_interval_ms())) {
            last_diag = now;
            s_diag_refresh_now = false;
#if FINDER_PERF_DIAG_ENABLED
            int64_t perf_op_start_us = esp_timer_get_time();
#endif
            poll_diagnostics_once();
#if FINDER_PERF_DIAG_ENABLED
            perf_cmd_note_op(s_perf_cmd, PERF_OP_DIAG, esp_timer_get_time() - perf_op_start_us);
#endif
        }
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        cam_phase = s_camera_model.phase;
        xSemaphoreGive(s_state_lock);
        if (cam_phase != FINDER_CAM_PHASE_OPEN_UNCONFIRMED &&
            (s_camera_refresh_now || last_camera == 0 ||
             (now - last_camera) > pdMS_TO_TICKS(CAMERA_REFRESH_MS))) {
            s_camera_refresh_now = false;
            last_camera = now;
#if FINDER_PERF_DIAG_ENABLED
            int64_t perf_op_start_us = esp_timer_get_time();
#endif
            refresh_camera();
#if FINDER_PERF_DIAG_ENABLED
            perf_cmd_note_op(s_perf_cmd, PERF_OP_CAMERA, esp_timer_get_time() - perf_op_start_us);
#endif
        }
        bool solving;
        int64_t last_validity_ms;
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        solving = s_state.solving;
        last_validity_ms = s_state.validity_last_host_ok_ms;
        xSemaphoreGive(s_state_lock);
        if (!assist_active && solving && (now - last_solve_poll) > pdMS_TO_TICKS(SOLVE_POLL_MS)) {
            last_solve_poll = now;
#if FINDER_PERF_DIAG_ENABLED
            int64_t perf_op_start_us = esp_timer_get_time();
#endif
            poll_solve_once();
#if FINDER_PERF_DIAG_ENABLED
            perf_cmd_note_op(s_perf_cmd, PERF_OP_SOLVE, esp_timer_get_time() - perf_op_start_us);
#endif
#if FINDER_SIM_STOP_ENABLED
            if (!usb_link_stop_active()) {
                sync_after_solve_poll();
            }
#endif
        } else if (!assist_active && !solving) {
#if FINDER_SIM_STOP_ENABLED
            if (!usb_link_stop_active()) {
                sync_after_solve_poll();
            }
#endif
            /* R12/14R5: a successful overlay response already applied solve
             * validity (it updates validity_last_host_ok_ms), so merge the
             * duplicate periodic validity poll while overlay is refreshing. */
            int64_t validity_now_ms = esp_timer_get_time() / 1000;
            if (finder_poll_validity_due(last_validity_ms, 0, validity_now_ms,
                                         VALIDITY_POLL_MS)) {
#if FINDER_PERF_DIAG_ENABLED
                int64_t perf_op_start_us = esp_timer_get_time();
#endif
                poll_validity_once();
#if FINDER_PERF_DIAG_ENABLED
                perf_cmd_note_op(s_perf_cmd, PERF_OP_VALIDITY, esp_timer_get_time() - perf_op_start_us);
#endif
            }
            bool overlay;
            xSemaphoreTake(s_state_lock, portMAX_DELAY);
            overlay = s_state.overlay_enabled;
            bool stale = s_state.validity_seen && s_state.solution_state != SOLVE_VAL_FRESH;
            xSemaphoreGive(s_state_lock);
            bool can_overlay = overlay && g_screen_on && !g_preview_pause && !g_calibrating;
            if (overlay && stale) {
                /* Non-fresh solve: never request/draw position-dependent labels. */
                xSemaphoreTake(s_state_lock, portMAX_DELAY);
                s_state.overlay_valid = false;
                s_state.target_n = 0;
                xSemaphoreGive(s_state_lock);
            } else if (can_overlay && last_overlay == 0) {
                last_overlay = now;   /* first refresh after enabling */
#if FINDER_PERF_DIAG_ENABLED
                int64_t perf_op_start_us = esp_timer_get_time();
#endif
                refresh_overlay();
#if FINDER_PERF_DIAG_ENABLED
                perf_cmd_note_op(s_perf_cmd, PERF_OP_OVERLAY, esp_timer_get_time() - perf_op_start_us);
#endif
            } else if (can_overlay && (now - last_overlay) > pdMS_TO_TICKS(OVERLAY_REFRESH_MS)) {
                last_overlay = now;
#if FINDER_PERF_DIAG_ENABLED
                int64_t perf_op_start_us = esp_timer_get_time();
#endif
                refresh_overlay();
#if FINDER_PERF_DIAG_ENABLED
                perf_cmd_note_op(s_perf_cmd, PERF_OP_OVERLAY, esp_timer_get_time() - perf_op_start_us);
#endif
            }
        }
        if (last_optics == 0 || (now - last_optics) > pdMS_TO_TICKS(OPTICS_REFRESH_MS)) {
            last_optics = now;
#if FINDER_PERF_DIAG_ENABLED
            int64_t perf_optics_start_us = esp_timer_get_time();
#endif
            refresh_optics_profiles();
#if FINDER_PERF_DIAG_ENABLED
            perf_cmd_note_op(s_perf_cmd, PERF_OP_OPTICS, esp_timer_get_time() - perf_optics_start_us);
            int64_t perf_angular_start_us = esp_timer_get_time();
#endif
            refresh_angular_scale();
#if FINDER_PERF_DIAG_ENABLED
            perf_cmd_note_op(s_perf_cmd, PERF_OP_ANGULAR, esp_timer_get_time() - perf_angular_start_us);
#endif
        }
        if (!assist_active) {
#if FINDER_PERF_DIAG_ENABLED
            int64_t perf_lock_start_us = esp_timer_get_time();
#endif
            target_lock_resolve_service();
#if FINDER_PERF_DIAG_ENABLED
            perf_cmd_note_op(s_perf_cmd, PERF_OP_TARGET_LOCK, esp_timer_get_time() - perf_lock_start_us);
#endif
        }
    }
}

/* ---------- worker: preview ---------- */

#if FINDER_JPEG_HW_DECODE_ENABLED
/* R06: optional ESP32-P4 native JPEG path.  Default-off Kconfig; any failure
 * falls back to the existing software decoder.  The native driver pads rows
 * to MCU boundaries (e.g. 720x540 -> 720x544 storage); finder_jpeg_layout
 * computes storage requirements and compacts only the visible rows so display,
 * coordinates and overlays always use visible width x height. */
static jpeg_decoder_handle_t s_jpeg_hw_engine = NULL;
static uint8_t s_jpeg_hw_fail_streak = 0;
static bool s_jpeg_hw_disabled = false;

static bool finder_jpeg_hw_sample_type(jpeg_down_sampling_type_t method, uint8_t *out)
{
    if (out == NULL) {
        return false;
    }
    switch (method) {
    case JPEG_DOWN_SAMPLING_YUV444:
        *out = (uint8_t)FINDER_JPEG_SAMPLE_444;
        return true;
    case JPEG_DOWN_SAMPLING_YUV422:
        *out = (uint8_t)FINDER_JPEG_SAMPLE_422;
        return true;
    case JPEG_DOWN_SAMPLING_YUV420:
        *out = (uint8_t)FINDER_JPEG_SAMPLE_420;
        return true;
    default:
        /* GRAY input maps to GRAY output in the hardware driver, while this
         * pipeline consumes RGB565; keep the software decoder for it. */
        return false;
    }
}

static uint8_t *decode_jpeg_native_attempt(const uint8_t *jpeg, size_t len,
                                           uint8_t *buffer, size_t capacity,
                                           int *out_w, int *out_h, const char **why)
{
    if (s_jpeg_hw_disabled) {
        *why = "native disabled";
        return NULL;
    }
    if (jpeg == NULL || buffer == NULL || len == 0 || len > 0xFFFFFFFFu ||
        out_w == NULL || out_h == NULL) {
        *why = "native arg";
        return NULL;
    }
    if ((((uintptr_t)jpeg) & 15u) != 0 || (((uintptr_t)buffer) & 63u) != 0) {
        *why = "native align";
        return NULL;
    }
    jpeg_decode_picture_info_t info;
    memset(&info, 0, sizeof(info));
    if (jpeg_decoder_get_info(jpeg, (uint32_t)len, &info) != ESP_OK) {
        *why = "native header";
        return NULL;
    }
    if (info.width == 0u || info.height == 0u ||
        info.width > PREVIEW_MAX_EDGE || info.height > PREVIEW_MAX_EDGE) {
        *why = "native too large";
        return NULL;
    }
    uint8_t sample = 0;
    if (!finder_jpeg_hw_sample_type(info.sample_method, &sample)) {
        *why = "native sampling";
        return NULL;
    }
    finder_jpeg_geometry_t geom;
    if (!finder_jpeg_geometry(info.width, info.height, sample, capacity, &geom)) {
        *why = "native too large";
        return NULL;
    }
    if ((geom.storage_bytes & 63u) != 0u) {
        *why = "native align size";
        return NULL;
    }
    if (s_jpeg_hw_engine == NULL) {
        jpeg_decode_engine_cfg_t engine_cfg = {
            .intr_priority = 0,
            .timeout_ms = 500,
        };
        if (jpeg_new_decoder_engine(&engine_cfg, &s_jpeg_hw_engine) != ESP_OK) {
            s_jpeg_hw_engine = NULL;
            s_jpeg_hw_disabled = true;
            *why = "native open";
            return NULL;
        }
    }
    jpeg_decode_cfg_t decode_cfg = {
        .output_format = JPEG_DECODE_OUT_FORMAT_RGB565,
        /* Small-endian element order to match software RGB565_LE / LVGL. */
        .rgb_order = JPEG_DEC_RGB_ELEMENT_ORDER_BGR,
        .conv_std = JPEG_YUV_RGB_CONV_STD_BT601,
    };
    uint32_t out_size = 0;
    esp_err_t ret = jpeg_decoder_process(s_jpeg_hw_engine, &decode_cfg, jpeg,
                                         (uint32_t)len, buffer,
                                         (uint32_t)geom.storage_bytes, &out_size);
    if (ret != ESP_OK || out_size != (uint32_t)geom.storage_bytes) {
        jpeg_del_decoder_engine(s_jpeg_hw_engine);
        s_jpeg_hw_engine = NULL;
        if (s_jpeg_hw_fail_streak < 255u) {
            s_jpeg_hw_fail_streak++;
        }
        if (s_jpeg_hw_fail_streak >= 3u) {
            s_jpeg_hw_disabled = true;
        }
        *why = ret != ESP_OK ? "native process" : "native size";
        return NULL;
    }
    if (finder_jpeg_compact_rgb565(buffer, &geom) != geom.visible_bytes) {
        *why = "native compact";
        return NULL;
    }
    s_jpeg_hw_fail_streak = 0;
    *out_w = (int)info.width;
    *out_h = (int)info.height;
    return buffer;
}
#endif

static uint8_t *decode_jpeg(const uint8_t *jpeg, size_t len, uint8_t *out_buffer,
                            int *out_w, int *out_h, const char **why)
{
#if FINDER_JPEG_HW_DECODE_ENABLED
    const char *native_why = "";
    uint8_t *native = decode_jpeg_native_attempt(jpeg, len,
                                                 out_buffer != NULL ? out_buffer : g_decode_buf,
                                                 PREVIEW_BUF_BYTES, out_w, out_h,
                                                 &native_why);
    if (native != NULL) {
        return native;
    }
    (void)native_why;
#endif
    jpeg_dec_config_t config = {
        .output_type = JPEG_PIXEL_FORMAT_RGB565_LE,
        .scale = {0, 0},
        .clipper = {0, 0},
        .rotate = JPEG_ROTATE_0D,
        .block_enable = false,
    };
    jpeg_dec_handle_t decoder = NULL;
    if (jpeg_dec_open(&config, &decoder) != JPEG_ERR_OK) {
        *why = "dec open";
        return NULL;
    }
    jpeg_dec_io_t io = {0};
    jpeg_dec_header_info_t info = {0};
    io.inbuf = (uint8_t *)jpeg;
    io.inbuf_len = (int)len;
    io.inbuf_remain = (int)len;
    uint8_t *out = NULL;
    jpeg_error_t ret = jpeg_dec_parse_header(decoder, &io, &info);
    if (ret != JPEG_ERR_OK) {
        *why = "parse header";
        goto done;
    }
    int out_len = 0;
    ret = jpeg_dec_get_outbuf_len(decoder, &out_len);
    if (ret != JPEG_ERR_OK) {
        *why = "outbuf len";
        goto done;
    }
    if (info.width > PREVIEW_MAX_EDGE || info.height > PREVIEW_MAX_EDGE ||
        out_len <= 0 || (size_t)out_len > PREVIEW_BUF_BYTES) {
        *why = "too large";
        goto done;
    }
    {
        /* Decode into out_buffer (inactive display buffer for the Day
         * identity fast path, otherwise the dedicated source scratch buffer;
         * the display buffer LVGL is reading is never a decode target). */
        uint8_t *buffer = out_buffer != NULL ? out_buffer : g_decode_buf;
        if (buffer == NULL) {
            *why = "no buffer";
            goto done;
        }
        io.inbuf = (uint8_t *)jpeg;
        io.inbuf_len = (int)len;
        io.inbuf_remain = (int)len;
        io.outbuf = buffer;
        io.out_size = out_len;
        ret = jpeg_dec_process(decoder, &io);
        if (ret != JPEG_ERR_OK) {
            *why = "process";
            goto done;
        }
        *out_w = info.width;
        *out_h = info.height;
        out = buffer;
    }
done:
    jpeg_dec_close(decoder);
    return out;
}

static const cJSON *meta_header_ci(const cJSON *headers, const char *name)
{
    if (!cJSON_IsObject(headers)) {
        return NULL;
    }
    const cJSON *item = NULL;
    cJSON_ArrayForEach(item, headers) {
        if (item->string != NULL && strcasecmp(item->string, name) == 0) {
            return item;
        }
    }
    return NULL;
}

static void parse_preview_meta(const char *body, preview_meta_t *out)
{
    memset(out, 0, sizeof(*out));
    out->exposure_ms = -1.0f;
    out->frame_age_ms = -1;
    cJSON *root = cJSON_Parse(body);
    if (root == NULL) {
        return;
    }
    const cJSON *headers = cJSON_GetObjectItem(root, "headers");
    if (cJSON_IsObject(headers)) {
        const cJSON *v;
        v = meta_header_ci(headers, "X-Frame-End-Utc");
        if (cJSON_IsString(v) && v->valuestring[0] != '\0') {
            snprintf(out->frame_end, sizeof(out->frame_end), "%s", v->valuestring);
            out->have_frame_end = true;
        }
        v = meta_header_ci(headers, "X-Frame-Index");
        if (cJSON_IsString(v) && v->valuestring[0] != '\0') {
            long long idx = atoll(v->valuestring);
            if (idx >= 0 && idx <= 2147483647LL) {
                out->frame_index = (int)idx;
                out->have_frame_index = true;
            }
        }
        v = meta_header_ci(headers, "X-Live-Reused");
        if (cJSON_IsString(v) && strcmp(v->valuestring, "1") == 0) {
            out->reused = true;
        }
        v = meta_header_ci(headers, "X-Exposure-Ms");
        if (cJSON_IsString(v)) {
            double d = atof(v->valuestring);
            if (d >= 0.0) {
                out->exposure_ms = (float)d;
            }
        }
        v = meta_header_ci(headers, "X-Frame-Age-Ms");
        if (cJSON_IsString(v)) {
            long long a = atoll(v->valuestring);
            if (a >= 0) {
                out->frame_age_ms = (int64_t)a;
            }
        }
        v = meta_header_ci(headers, "X-Live-State");
        if (cJSON_IsString(v) && v->valuestring[0] != '\0') {
            snprintf(out->host_state, sizeof(out->host_state), "%s", v->valuestring);
            out->have_host_state = true;
        }
        v = meta_header_ci(headers, "X-Frame-Repeat");
        if (cJSON_IsString(v) && strcmp(v->valuestring, "1") == 0) {
            out->repeat = true;
        }
        const cJSON *fw = meta_header_ci(headers, "X-Camera-Frame-Width");
        const cJSON *fh = meta_header_ci(headers, "X-Camera-Frame-Height");
        if (cJSON_IsString(fw) && cJSON_IsString(fh)) {
            int w = atoi(fw->valuestring);
            int h = atoi(fh->valuestring);
            if (w > 0 && h > 0 && w <= 1000000 && h <= 1000000) {
                out->frame_w = w;
                out->frame_h = h;
                out->have_frame_size = true;
            }
        }
    }
    cJSON_Delete(root);
}

static void preview_note_frame(const preview_meta_t *meta, int64_t now_ms)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    if (meta->have_frame_size) {
        /* Authoritative live camera frame dimensions (camera frame pixels);
         * used for calibration point selection even before a solve exists. */
        if ((meta->frame_w != s_state.cam_w || meta->frame_h != s_state.cam_h) &&
            s_state.lock.active) {
            lock_clear_position_locked(&s_state.lock);
        }
        s_state.cam_w = meta->frame_w;
        s_state.cam_h = meta->frame_h;
    }
    finder_freshness_note_usb_rx(&s_freshness, now_ms);
    finder_freshness_note_frame(&s_freshness, now_ms,
                                meta->have_frame_end ? meta->frame_end : NULL,
                                meta->reused ? 1 : 0,
                                meta->exposure_ms,
                                meta->frame_age_ms,
                                meta->have_host_state ? meta->host_state : NULL);
    xSemaphoreGive(s_state_lock);
}

static void pv_health_session_start(int64_t now_ms, bool restoring)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_pv_note_session_start(&s_pv_health, now_ms, restoring);
    xSemaphoreGive(s_state_lock);
}

static void pv_health_session_end(int64_t now_ms)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_pv_note_session_end(&s_pv_health, now_ms);
    xSemaphoreGive(s_state_lock);
}

static void pv_health_update(int64_t now_ms, const preview_meta_t *meta,
                             bool jpeg_present, bool rendered);

static void pv_health_frame(int64_t now_ms, const preview_meta_t *meta)
{
    pv_health_update(now_ms, meta, true, true);
}

static void pv_health_update(int64_t now_ms, const preview_meta_t *meta,
                             bool jpeg_present, bool rendered)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_pv_note_update(&s_pv_health, now_ms,
                          meta->have_frame_end ? meta->frame_end : NULL,
                          meta->exposure_ms,
                          meta->have_host_state ? meta->host_state : NULL,
                          jpeg_present, rendered);
    xSemaphoreGive(s_state_lock);
}

static void pv_health_decode_error(int64_t now_ms)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_pv_note_decode_error(&s_pv_health, now_ms);
    xSemaphoreGive(s_state_lock);
}

static void pv_health_transport_error(int64_t now_ms)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_pv_note_transport_error(&s_pv_health, now_ms);
    xSemaphoreGive(s_state_lock);
}

static void pv_health_resume(int64_t now_ms, bool restoring)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_pv_note_resume(&s_pv_health, now_ms, restoring);
    xSemaphoreGive(s_state_lock);
}

static void pv_health_reset(void)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_pv_reset(&s_pv_health);
    xSemaphoreGive(s_state_lock);
}

static void preview_task(void *arg)
{
    (void)arg;
    static link_response_t resp;
    if (!resp_bind(&resp, RESP_SLOT_PREVIEW) || s_jpeg_buf == NULL ||
        g_img_buf_a == NULL || g_img_buf_b == NULL || g_decode_buf == NULL) {
        finder_health_mark_failed(FINDER_RES_PREVIEW_BUFFERS);
        finder_health_mark_failed(FINDER_RES_PREVIEW_TASK);
        return;
    }
    finder_health_set_ready(FINDER_RES_PREVIEW_TASK, true);
    char session[48] = "";
    TickType_t last_frame_req = 0;
    uint32_t handled_retry_gen = 0;
    bool preview_restoring = false;
    bool was_paused = false;
    int64_t stat_last_ms = 0;
    uint32_t stat_frames = 0;
    uint32_t stat_red_frames = 0;
    int64_t stat_conv_sum_us = 0;
    int64_t stat_conv_max_us = 0;
    uint32_t frame_err_streak = 0;
    uint32_t session_err_streak = 0;
    uint32_t preview_rendered_gen = 0;
#if FINDER_PERF_DIAG_ENABLED
    perf_req_record_t *perf_req_cur = NULL;
    if (s_perf_pv == NULL) {
        s_perf_pv = heap_caps_calloc(1, sizeof(*s_perf_pv),
                                     MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    }
    if (s_perf_pv == NULL) {
        finder_health_mark_failed(FINDER_RES_DIAG_PERF);
        finder_health_note_alloc_failure();
        ESP_LOGW(FINDER_TAG_PERF, "diagnostic perf buffer unavailable; preview perf disabled");
    }
    perf_preview_reset(s_perf_pv, esp_timer_get_time());
    ESP_LOGI(FINDER_TAG_PERF, "preview task start ptr=%d", s_perf_pv != NULL ? 1 : 0);
#endif
    while (true) {
#if FINDER_PERF_DIAG_ENABLED
        s_perf_pv_stack = uxTaskGetStackHighWaterMark(NULL);
        int64_t perf_iter_start_us = esp_timer_get_time();
        perf_preview_maybe_report(s_perf_pv, perf_iter_start_us);
#endif
        if (!g_screen_on) {
            /* Screens off: keep the USB session and camera untouched, just
             * stop pulling preview frames to reduce load. */
            was_paused = true;
            vTaskDelay(pdMS_TO_TICKS(100));
            continue;
        }
        if (g_wake_refresh) {
            g_wake_refresh = false;
            last_frame_req = 0;
        }
        if (g_preview_hold) {
            /* Camera switch: stop only this device's own preview session and
             * confirm it ended before the worker may call camera.select. */
            if (session[0] != '\0') {
                if (preview_stop_owned_session(session, &resp)) {
                    session[0] = '\0';
                    xSemaphoreTake(s_state_lock, portMAX_DELAY);
                    s_state.preview_active = false;
                    xSemaphoreGive(s_state_lock);
                    pv_health_session_end(esp_timer_get_time() / 1000);
                    preview_restoring = true;
                    s_preview_foreign_active = false;
                    g_preview_hold_foreign = false;
                    g_preview_hold_ack = true;
                } else {
                    vTaskDelay(pdMS_TO_TICKS(200));
                    continue;
                }
            } else {
                g_preview_hold_foreign = s_preview_foreign_active;
                g_preview_hold_ack = true;
            }
            was_paused = true;
            last_frame_req = 0;
            vTaskDelay(pdMS_TO_TICKS(50));
            continue;
        }
        if (!g_preview_hold && (g_preview_hold_ack || g_preview_hold_foreign)) {
            g_preview_hold_ack = false;
            g_preview_hold_foreign = false;
        }
        if (g_preview_pause) {
            /* Opaque modal covers the preview: stop polling frames so the USB
             * link is idle for camera.set readback commands. */
            was_paused = true;
            last_frame_req = 0;
            vTaskDelay(pdMS_TO_TICKS(50));
            continue;
        }
#if FINDER_SIM_STOP_ENABLED
        if (usb_link_stop_active()) {
            /* Pause new preview requests while STOP is in flight; resume with
             * a forced fresh frame once the STOP outcome is terminal. */
            was_paused = true;
            last_frame_req = 0;
            vTaskDelay(pdMS_TO_TICKS(40));
            continue;
        }
#endif
        if (s_ui_pending) {
            vTaskDelay(pdMS_TO_TICKS(20));
            continue;
        }
        if (usb_link_state() != LINK_STATE_PAIRED) {
            if (session[0] != '\0') {
                preview_stop_owned_session(session, &resp);
                session[0] = '\0';
            }
            s_preview_foreign_active = false;
            xSemaphoreTake(s_state_lock, portMAX_DELAY);
            s_state.preview_active = false;
            xSemaphoreGive(s_state_lock);
            pv_health_reset();
            preview_restoring = false;
            was_paused = false;
            vTaskDelay(pdMS_TO_TICKS(PREVIEW_PAUSED_MS));
            continue;
        }
        /* Coming back from screen-off/modal pause: the same session continues
         * but local freshness restarts so a pause is never called frozen. */
        if (was_paused) {
            was_paused = false;
            last_frame_req = 0;
            pv_health_resume(esp_timer_get_time() / 1000, session[0] != '\0');
        }
        /* Explicit Retry preview from System Status: stop only this device's
         * own preview session and start it again; never touch other clients. */
        uint32_t retry_gen = s_preview_retry_gen;
        if (retry_gen != handled_retry_gen) {
            handled_retry_gen = retry_gen;
            if (session[0] != '\0') {
                /* Owned stop only: never stop another client's preview. */
                preview_stop_owned_session(session, &resp);
                session[0] = '\0';
            }
            s_preview_force_gen++;
            frame_err_streak = 0;
            session_err_streak = 0;
            preview_restoring = true;
            pv_health_session_end(esp_timer_get_time() / 1000);
#if FINDER_PERF_DIAG_ENABLED
            perf_preview_note_manual_restart(s_perf_pv, esp_timer_get_time());
            perf_preview_note_session_restart(s_perf_pv);
#endif
            last_frame_req = 0;
        }
        if (session[0] == '\0') {
            char start_params[192];
            snprintf(start_params, sizeof(start_params),
                     "{\"max_frames\":%d,\"max_seconds\":%d,\"max_edge\":%d,"
                     "\"jpeg_quality\":%d,\"auto_stretch\":true,\"owner\":\"" FINDER_PREVIEW_OWNER "\"}",
                     PREVIEW_MAX_FRAMES, PREVIEW_MAX_SECONDS, PREVIEW_MAX_EDGE,
                     PREVIEW_JPEG_QUALITY);
            if (gateway_command("live_preview.start", start_params, &resp,
                                PREVIEW_START_TIMEOUT_MS)) {
                cJSON *root = cJSON_Parse(resp.body);
                const cJSON *result = root ? result_of(root) : NULL;
                const cJSON *sid = result ? cJSON_GetObjectItem(result, "session_id") : NULL;
                const cJSON *got_edge = result ? cJSON_GetObjectItem(result, "max_edge") : NULL;
                const cJSON *got_q = result ? cJSON_GetObjectItem(result, "jpeg_quality") : NULL;
                const cJSON *owned_item = result ? cJSON_GetObjectItem(result, "owned") : NULL;
                bool owned = (owned_item == NULL || !cJSON_IsBool(owned_item) ||
                              cJSON_IsTrue(owned_item));
                bool mismatch = cJSON_IsString(sid) && cJSON_IsNumber(got_edge) &&
                                cJSON_IsNumber(got_q) &&
                                (got_edge->valueint != PREVIEW_MAX_EDGE ||
                                 got_q->valueint != PREVIEW_JPEG_QUALITY);
                char stale_sid[48] = "";
                if (mismatch) {
                    /* live_preview.start joins an existing session without
                     * changing its configuration.  Only our own tagged stale
                     * session may be replaced; a foreign owner's session is
                     * never stopped. */
                    snprintf(stale_sid, sizeof(stale_sid), "%s", sid->valuestring);
                } else if (cJSON_IsString(sid) && owned) {
                    snprintf(session, sizeof(session), "%s", sid->valuestring);
                    s_preview_force_gen++;
                    s_preview_foreign_active = false;
                    xSemaphoreTake(s_state_lock, portMAX_DELAY);
                    s_state.preview_active = true;
                    xSemaphoreGive(s_state_lock);
                    pv_health_session_start(esp_timer_get_time() / 1000,
                                            preview_restoring);
                    preview_restoring = false;
                } else if (cJSON_IsString(sid)) {
                    /* Another client owns the active session: read frames only
                     * through our own future session; never stop theirs. */
                    s_preview_foreign_active = true;
                }
                if (root) {
                    cJSON_Delete(root);
                }
                if (mismatch) {
                    if (owned) {
                        char stop_params[192];
                        snprintf(stop_params, sizeof(stop_params),
                                 "{\"session_id\":\"%s\",\"owner\":\"" FINDER_PREVIEW_OWNER "\"}",
                                 stale_sid);
                        gateway_command("live_preview.stop", stop_params, &resp,
                                        PREVIEW_STOP_TIMEOUT_MS);
                        vTaskDelay(pdMS_TO_TICKS(PREVIEW_RENEW_DELAY_MS));
                    } else {
                        s_preview_foreign_active = true;
                        vTaskDelay(pdMS_TO_TICKS(PREVIEW_RENEW_DELAY_MS));
                    }
                }
            } else {
                char message[96];
                if (resp.status == 0) {
                    snprintf(message, sizeof(message), "Preview start: no reply");
                } else {
                    error_message_from(&resp, message, sizeof(message));
                }
                state_set_message(message);
                ESP_LOGW(FINDER_TAG_PREVIEW, "live_preview.start failed: %s", message);
#if FINDER_PERF_DIAG_ENABLED
                perf_preview_note_start_fail(s_perf_pv);
#endif
            }
            if (session[0] == '\0') {
                uint32_t shift = session_err_streak < 2 ? session_err_streak : 2;
                uint32_t delay = PREVIEW_SESSION_RETRY_MS << shift;
                if (delay > PREVIEW_SESSION_RETRY_MAX_MS) {
                    delay = PREVIEW_SESSION_RETRY_MAX_MS;
                }
                if (session_err_streak < 8) session_err_streak++;
                vTaskDelay(pdMS_TO_TICKS(delay));
                continue;
            }
            session_err_streak = 0;
            last_frame_req = 0;
        }
        TickType_t now = xTaskGetTickCount();
        /* PREVIEW_MIN_GAP_MS is a minimum start-to-start request interval,
         * not an extra wait after the response.  When a request takes longer
         * than the gap, the next request starts immediately after the frame
         * is processed (still one in flight, bounded by the frame timeout);
         * when it returns faster, the remaining gap is waited in short steps
         * so UI commands/pause/retry are noticed promptly.  This removes the
         * artificial post-response idle interval while capping request rate. */
        if (last_frame_req != 0) {
            TickType_t gap_ticks = pdMS_TO_TICKS(PREVIEW_MIN_GAP_MS);
            TickType_t elapsed_ticks = now - last_frame_req;
            if (elapsed_ticks < gap_ticks) {
                TickType_t remain = gap_ticks - elapsed_ticks;
                TickType_t step = pdMS_TO_TICKS(20);
                if (step == 0) {
                    step = 1;
                }
                vTaskDelay(remain < step ? remain : step);
                continue;
            }
        }
        s_jpeg_len = 0;
        xSemaphoreTake(s_frame_sem, 0);
        TickType_t request_started = xTaskGetTickCount();
        last_frame_req = request_started;
#if FINDER_PERF_DIAG_ENABLED
        int64_t perf_req_start_us = esp_timer_get_time();
#endif
        uint32_t req_force_gen = s_preview_force_gen;
        bool force_full = (req_force_gen != preview_rendered_gen);
        usb_link_perf_t perf_link_pv;
        esp_err_t err = usb_link_request("GET", "/api/live/frame", NULL, session,
                                         force_full, &resp, PREVIEW_FRAME_TIMEOUT_MS,
                                         &perf_link_pv);
#if FINDER_PERF_DIAG_ENABLED
        perf_preview_note_request(s_perf_pv, perf_req_start_us, esp_timer_get_time(),
                                  s_jpeg_len, err == ESP_OK && resp.status == 200);
        perf_preview_note_link(s_perf_pv, &perf_link_pv);
        perf_req_cur = perf_preview_note_record(
            s_perf_pv, &perf_link_pv, perf_req_start_us - perf_iter_start_us,
            err == ESP_OK && resp.status == 200);
#else
        (void)perf_link_pv;
#endif
        if (g_preview_hold) {
            continue;
        }
        if (err != ESP_OK || resp.status != 200) {
            int status = resp.status;
            if (status == 404 || status == 410) {
                session[0] = '\0';
                xSemaphoreTake(s_state_lock, portMAX_DELAY);
                s_state.preview_active = false;
                xSemaphoreGive(s_state_lock);
                preview_restoring = true;
                pv_health_session_end(esp_timer_get_time() / 1000);
                frame_err_streak = 0;
#if FINDER_PERF_DIAG_ENABLED
                perf_preview_note_retry(s_perf_pv);
                perf_preview_note_renew(s_perf_pv, esp_timer_get_time(),
                                        finder_preview_renew_kind(status, resp.body));
                perf_preview_note_session_restart(s_perf_pv);
#endif
                vTaskDelay(pdMS_TO_TICKS(PREVIEW_RENEW_DELAY_MS));
            } else {
                pv_health_transport_error(esp_timer_get_time() / 1000);
                uint32_t shift = frame_err_streak < 3 ? frame_err_streak : 3;
                uint32_t delay = PREVIEW_FRAME_RETRY_MS << shift;
                if (delay > PREVIEW_FRAME_RETRY_MAX_MS) {
                    delay = PREVIEW_FRAME_RETRY_MAX_MS;
                }
                if (frame_err_streak < 8) frame_err_streak++;
#if FINDER_PERF_DIAG_ENABLED
                perf_preview_note_retry(s_perf_pv);
#endif
                vTaskDelay(pdMS_TO_TICKS(delay));
            }
            continue;
        }
        frame_err_streak = 0;
        preview_meta_t meta;
        parse_preview_meta(resp.body, &meta);
        if (s_jpeg_len == 0) {
            if (meta.repeat) {
                /* Relay confirmed the identical JPEG was already delivered:
                 * refresh freshness/host metadata only, skipping decode and
                 * LVGL image swap while keeping the displayed frame. */
                int64_t repeat_now_ms = esp_timer_get_time() / 1000;
                preview_note_frame(&meta, repeat_now_ms);
                pv_health_update(repeat_now_ms, &meta, false, false);
#if FINDER_PERF_DIAG_ENABLED
                perf_preview_note_repeat(s_perf_pv, &meta);
#endif
            }
            continue;
        }
        int w = 0, h = 0;
        const char *why = "";
        /* Phase 14R5: read display preferences before decode.  Identity with
         * no red conversion decodes directly into the inactive display buffer
         * (no extra copy); transformed/red frames decode into the dedicated
         * scratch buffer and use one combined red+orientation pass. */
        finder_prefs_t pv_prefs;
        finder_prefs_get(&pv_prefs);
        bool red_mode = (pv_prefs.theme == FINDER_PREFS_THEME_NIGHT ||
                         pv_prefs.theme == FINDER_PREFS_THEME_DEEP_NIGHT);
        uint8_t red_gain = red_mode
            ? (pv_prefs.theme == FINDER_PREFS_THEME_DEEP_NIGHT
                   ? FINDER_RED_GAIN_DEEP_NIGHT : FINDER_RED_GAIN_NIGHT)
            : 0u;
        finder_orientation_t orient;
        orient.rotation = pv_prefs.view_rotation <= 3u ? pv_prefs.view_rotation : 0u;
        orient.flip_h = pv_prefs.view_flip_h != 0u;
        orient.flip_v = pv_prefs.view_flip_v != 0u;
        bool direct_identity = finder_image_transform_identity(&orient) && !red_mode;
        uint8_t *dst = (g_displayed_buf == g_img_buf_a) ? g_img_buf_b : g_img_buf_a;
        uint8_t *decode_target = direct_identity ? dst : g_decode_buf;
        if (decode_target == NULL) {
            continue;
        }
#if FINDER_PERF_DIAG_ENABLED
        int64_t perf_decode_start_us = esp_timer_get_time();
#endif
        uint8_t *pixels = decode_jpeg(s_jpeg_buf, s_jpeg_len, decode_target,
                                      &w, &h, &why);
#if FINDER_PERF_DIAG_ENABLED
        int64_t perf_decode_us = esp_timer_get_time() - perf_decode_start_us;
#endif
        if (pixels == NULL) {
            pv_health_decode_error(esp_timer_get_time() / 1000);
#if FINDER_PERF_DIAG_ENABLED
            perf_preview_note_decode_fail(s_perf_pv);
#endif
            static int64_t last_log = 0;
            int64_t now_ms = esp_timer_get_time() / 1000;
            if (now_ms - last_log > 2000) {
                last_log = now_ms;
                ESP_LOGW(FINDER_TAG_PREVIEW, "JPEG decode failed (%u bytes): %s",
                         (unsigned)s_jpeg_len, why);
                char msg[96];
                snprintf(msg, sizeof(msg), "Preview decode fail: %s", why);
                state_set_message(msg);
            }
            continue;
        }
        if (!g_screen_on || g_preview_hold) {
            continue;
        }
        /* Pure ESP32 display transform: flips in source space first, then
         * clockwise rotation.  The decoded source buffer and SharpCap image
         * are never modified; all overlays share the same transform through
         * finder_coords using the stored orientation fields below.
         * Night/Deep Night red conversion and orientation are one traversal
         * from scratch into the inactive display buffer.  Identity/day frames
         * were decoded directly into the inactive display buffer above. */
        int out_w = 0, out_h = 0;
        finder_orient_dims(w, h, &orient, &out_w, &out_h);
        if (dst == NULL || out_w <= 0 || out_h <= 0 ||
            (size_t)out_w * (size_t)out_h * 2 > PREVIEW_BUF_BYTES) {
            continue;
        }
        int64_t conv_us = 0;
#if FINDER_PERF_DIAG_ENABLED
        int64_t perf_orient_start_us = esp_timer_get_time();
#endif
        if (!direct_identity) {
            finder_transform_rgb565((const uint16_t *)pixels, w, h,
                                    (uint16_t *)dst, &orient, red_gain);
        } else if (pixels != dst) {
            /* Defensive fallback if a decoder ever returns another buffer. */
            memcpy(dst, pixels, (size_t)out_w * (size_t)out_h * 2u);
        }
#if FINDER_PERF_DIAG_ENABLED
        int64_t perf_transform_us = esp_timer_get_time() - perf_orient_start_us;
        int64_t perf_orient_us = 0;
        if (!direct_identity) {
            if (red_mode) {
                conv_us = perf_transform_us;
            } else {
                perf_orient_us = perf_transform_us;
            }
        }
        int64_t perf_lock_start_us = esp_timer_get_time();
#endif
        if (bsp_display_lock(200)) {
#if FINDER_PERF_DIAG_ENABLED
            int64_t perf_lock_wait_us = esp_timer_get_time() - perf_lock_start_us;
            int64_t perf_swap_start_us = esp_timer_get_time();
#endif
            g_img_dsc.header.magic = LV_IMAGE_HEADER_MAGIC;
            g_img_dsc.header.cf = LV_COLOR_FORMAT_RGB565;
            g_img_dsc.header.w = (uint32_t)out_w;
            g_img_dsc.header.h = (uint32_t)out_h;
            g_img_dsc.header.stride = (uint32_t)(out_w * 2);
            g_img_dsc.data_size = (uint32_t)(out_w * out_h * 2);
            g_img_dsc.data = dst;
            g_displayed_buf = dst;
            lv_image_cache_drop(&g_img_dsc);
            lv_image_set_src(g_img, &g_img_dsc);
            xSemaphoreTake(s_state_lock, portMAX_DELAY);
            s_state.img_w = out_w;
            s_state.img_h = out_h;
            s_state.src_img_w = w;
            s_state.src_img_h = h;
            s_state.img_rot = orient.rotation;
            s_state.img_flip_h = orient.flip_h;
            s_state.img_flip_v = orient.flip_v;
            xSemaphoreGive(s_state_lock);
            g_first_frame_ready = true;
            s_preview_frame_seq++;
            bsp_display_unlock();
            preview_rendered_gen = req_force_gen;
#if FINDER_PERF_DIAG_ENABLED
            int64_t perf_swap_us = esp_timer_get_time() - perf_swap_start_us;
            int64_t perf_frame_now_us = esp_timer_get_time();
            perf_preview_note_frame(s_perf_pv, &meta, red_mode, perf_decode_us,
                                    conv_us, perf_orient_us, perf_lock_wait_us,
                                    perf_swap_us, perf_frame_now_us);
            if (perf_req_cur != NULL) {
                perf_req_cur->decode_us = perf_us_clamp(perf_decode_us);
                perf_req_cur->red_us = red_mode ? perf_us_clamp(conv_us) : 0;
                perf_req_cur->orient_us = perf_us_clamp(perf_orient_us);
                perf_req_cur->lvgl_lock_us = perf_us_clamp(perf_lock_wait_us);
                perf_req_cur->submit_us = perf_us_clamp(perf_swap_us);
                perf_req_cur->frame_total_us =
                    perf_us_clamp(perf_frame_now_us - perf_req_start_us);
                perf_req_cur->flags |= 2u;
                if (s_perf_pv != NULL) {
                    s_perf_pv->last_req = *perf_req_cur;
                }
            }
#endif
            int64_t ok_ms = esp_timer_get_time() / 1000;
            preview_note_frame(&meta, ok_ms);
            pv_health_frame(ok_ms, &meta);
            if (stat_last_ms == 0) {
                stat_last_ms = ok_ms;
            }
            stat_frames++;
            if (red_mode) {
                stat_red_frames++;
            }
            stat_conv_sum_us += conv_us;
            if (conv_us > stat_conv_max_us) {
                stat_conv_max_us = conv_us;
            }
            if (ok_ms - stat_last_ms > 5000) {
                int64_t elapsed_ms = ok_ms - stat_last_ms;
                long long avg_us = stat_frames ? (long long)(stat_conv_sum_us / stat_frames) : 0;
                (void)elapsed_ms;
                (void)avg_us;
                FINDER_LOGD(FINDER_TAG_PREVIEW,
                            "preview frame %dx%d (%u bytes) red=%u/%u conv avg=%lldus max=%lldus fps=%.2f",
                            w, h, (unsigned)s_jpeg_len, (unsigned)stat_red_frames,
                            (unsigned)stat_frames, avg_us, (long long)stat_conv_max_us,
                            (double)stat_frames * 1000.0 / (double)elapsed_ms);
                stat_last_ms = ok_ms;
                stat_frames = 0;
                stat_red_frames = 0;
                stat_conv_sum_us = 0;
                stat_conv_max_us = 0;
            }
        } else {
#if FINDER_PERF_DIAG_ENABLED
            perf_preview_note_lock_fail(s_perf_pv);
#endif
        }
    }
}

/* ---------- UI ---------- */

static void send_ui_cmd_gen(uint8_t kind, uint8_t index, uint16_t gen)
{
    if (s_cmd_queue == NULL || !s_boot_init_done ||
        !finder_health_resource_ok(FINDER_RES_USB_LINK) ||
        !finder_health_resource_ok(FINDER_RES_RESPONSE_POOL) ||
        !finder_health_resource_ok(FINDER_RES_CMD_TASK)) {
        /* A failed command worker or response buffer must never accept a
         * camera write; the resource notice explains why the UI is idle. */
        s_ui_pending = false;
        return;
    }
    ui_cmd_t cmd = {.kind = kind, .index = index, .gen = gen};
#if FINDER_PERF_DIAG_ENABLED
    cmd.queued_us = esp_timer_get_time();
#endif
    s_ui_pending = true;
    if (xQueueSend(s_cmd_queue, &cmd, 0) != pdTRUE) {
        s_ui_pending = false;
    }
}

static void send_ui_cmd(uint8_t kind, uint8_t index)
{
    send_ui_cmd_gen(kind, index, 0);
}

static bool optics_submit_request(int op, const char *profile_id, float x, float y,
                                  const char *geometry_key)
{
    if (op == OPTICS_OP_NONE || profile_id == NULL || profile_id[0] == '\0') {
        return false;
    }
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    if (s_optics_req.inflight) {
        xSemaphoreGive(s_state_lock);
        return false;
    }
    s_optics_req.inflight = true;
    s_optics_req.op = op;
    s_optics_req.seq++;
    s_optics_req.x = x;
    s_optics_req.y = y;
    snprintf(s_optics_req.profile_id, sizeof(s_optics_req.profile_id), "%s", profile_id);
    if (geometry_key != NULL) {
        snprintf(s_optics_req.geometry_key, sizeof(s_optics_req.geometry_key), "%s",
                 geometry_key);
    } else {
        s_optics_req.geometry_key[0] = '\0';
    }
    xSemaphoreGive(s_state_lock);
#if FINDER_SIM_STOP_ENABLED
    sync_ui_invalidate_external("optics_changed");
#endif
    send_ui_cmd(CMD_OPTICS_OP, 0);
    return true;
}

static bool optics_busy(void)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    bool busy = s_optics_req.inflight;
    xSemaphoreGive(s_state_lock);
    return busy;
}

static bool optics_copy_active(optics_status_t *status, optics_profile_t *profile)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    if (status != NULL) {
        *status = s_state.optics;
    }
    bool found = false;
    if (s_state.optics.active_index >= 0 &&
        s_state.optics.active_index < s_state.optics.count &&
        s_state.optics.active_index < FINDER_OPTICS_MAX_PROFILES) {
        if (profile != NULL) {
            *profile = s_optics_profiles[s_state.optics.active_index];
        }
        found = true;
    }
    xSemaphoreGive(s_state_lock);
    return found;
}

static void exp_click_cb(lv_event_t *e)
{
    lv_obj_t *btn = lv_event_get_target(e);
    uint16_t gen = ++s_exp_req_gen;
    state_set_message("Setting exposure...");
    send_ui_cmd_gen(CMD_SET_EXP, (uint8_t)(intptr_t)lv_obj_get_user_data(btn), gen);
}

static void gain_click_cb(lv_event_t *e)
{
    lv_obj_t *btn = lv_event_get_target(e);
    uint16_t gen = ++s_gain_req_gen;
    state_set_message("Setting gain...");
    send_ui_cmd_gen(CMD_SET_GAIN, (uint8_t)(intptr_t)lv_obj_get_user_data(btn), gen);
}

static bool camera_controls_ready(void)
{
    if (!finder_health_resource_ok(FINDER_RES_USB_LINK) ||
        !finder_health_resource_ok(FINDER_RES_RESPONSE_POOL) ||
        !finder_health_resource_ok(FINDER_RES_CMD_TASK)) {
        return false;   /* failed link/response pool/cmd worker disables writes */
    }
    bool ready = false;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    ready = s_camera_model.phase == FINDER_CAM_PHASE_READY;
    xSemaphoreGive(s_state_lock);
    return ready;
}

static void solve_click_cb(lv_event_t *e)
{
    lv_event_code_t code = lv_event_get_code(e);
    if (code == LV_EVENT_PRESSED) {
        g_solve_long_fired = false;
        return;
    }
    if (code == LV_EVENT_LONG_PRESSED) {
        if (g_calibrating || g_modal_open) {
            return;
        }
        g_solve_long_fired = true;
        solve_assist_open();
        return;
    }
    if (code == LV_EVENT_CLICKED) {
        if (g_solve_long_fired) {
            /* Long press opened Solve Assist; releasing must not also trigger
             * an ordinary solve. */
            g_solve_long_fired = false;
            return;
        }
        if (g_calibrating || g_modal_open) {
            return;
        }
        send_ui_cmd(CMD_SOLVE, 0);
    }
}
static void overlay_click_cb(lv_event_t *e)
{
    (void)e;
    if (!camera_controls_ready()) {
        state_set_message("Select a camera first");
        return;
    }
    send_ui_cmd(CMD_OVERLAY_TOGGLE, 0);
}
static void mag_down_cb(lv_event_t *e) { (void)e; send_ui_cmd(CMD_MAG_DOWN, 0); }
static void mag_up_cb(lv_event_t *e) { (void)e; send_ui_cmd(CMD_MAG_UP, 0); }

static void apply_zoom(float zoom)
{
    if (zoom < FINDER_ZOOM_MIN) zoom = FINDER_ZOOM_MIN;
    if (zoom > FINDER_ZOOM_MAX) zoom = FINDER_ZOOM_MAX;
    g_zoom = zoom;
    if (g_zoom <= 1.0f) {
        g_pan_x = 0.0f;
        g_pan_y = 0.0f;
    }
}

static void zoom_in_cb(lv_event_t *e)
{
    (void)e;
    apply_zoom(g_zoom * FINDER_ZOOM_STEP);
    FINDER_LOGD(FINDER_TAG_UI, "zoom %.2f (button +)", (double)g_zoom);
}

static void zoom_out_cb(lv_event_t *e)
{
    (void)e;
    float next = g_zoom / FINDER_ZOOM_STEP;
    apply_zoom(next < 1.05f ? 1.0f : next);
    FINDER_LOGD(FINDER_TAG_UI, "zoom %.2f (button -)", (double)g_zoom);
}

static uint32_t role_color(uint8_t role)
{
    const theme_palette_t *p = pal();
    switch (role) {
    case LBL_DIM: return p->dim;
    case LBL_ACCENT: return p->accent;
    case LBL_INFO: return p->info;
    case LBL_OK: return p->ok;
    case LBL_BAD: return p->bad;
    case LBL_TEXT:
    default: return p->text;
    }
}

static void register_button(lv_obj_t *btn)
{
    if (btn != NULL && g_btn_reg_n < (int)(sizeof(g_btn_reg) / sizeof(g_btn_reg[0]))) {
        g_btn_reg[g_btn_reg_n++] = btn;
    }
}

static lv_obj_t *make_button(lv_obj_t *parent, const char *text, int x, int y, int w, int h,
                             lv_event_cb_t cb)
{
    const theme_palette_t *p = pal();
    lv_obj_t *btn = lv_button_create(parent);
    lv_obj_set_pos(btn, x, y);
    lv_obj_set_size(btn, w, h);
    lv_obj_set_style_bg_color(btn, lv_color_hex(p->btn), 0);
    lv_obj_set_style_bg_color(btn, lv_color_hex(p->btn_pressed), LV_STATE_PRESSED);
    lv_obj_set_style_bg_opa(btn, LV_OPA_COVER, 0);
    lv_obj_set_style_radius(btn, 10, 0);
    lv_obj_set_style_shadow_width(btn, 0, 0);
    lv_obj_set_style_border_width(btn, 0, 0);
    lv_obj_set_style_outline_width(btn, 0, 0);
    lv_obj_set_style_outline_width(btn, 0, LV_STATE_FOCUSED);
    lv_obj_set_style_outline_width(btn, 0, LV_STATE_FOCUS_KEY);
    lv_obj_t *label = lv_label_create(btn);
    lv_label_set_text(label, text);
    lv_obj_set_style_text_color(label, lv_color_hex(p->text), 0);
    lv_obj_set_style_text_color(label, lv_color_hex(p->text), LV_STATE_PRESSED);
    lv_obj_center(label);
    register_button(btn);
    if (cb != NULL) {
        lv_obj_add_event_cb(btn, cb, LV_EVENT_CLICKED, NULL);
    }
    return btn;
}

static lv_obj_t *make_label(lv_obj_t *parent, const char *text, int x, int y, uint8_t role)
{
    lv_obj_t *label = lv_label_create(parent);
    lv_label_set_text(label, text);
    lv_obj_set_pos(label, x, y);
    lv_obj_set_style_text_color(label, lv_color_hex(role_color(role)), 0);
    if (g_lbl_reg_n < (int)(sizeof(g_lbl_reg) / sizeof(g_lbl_reg[0]))) {
        g_lbl_role[g_lbl_reg_n] = role;
        g_lbl_reg[g_lbl_reg_n++] = label;
    }
    return label;
}

static void set_backlight(uint8_t percent)
{
    if (percent < FINDER_BRIGHTNESS_MIN) percent = FINDER_BRIGHTNESS_MIN;
    if (percent > FINDER_BRIGHTNESS_MAX) percent = FINDER_BRIGHTNESS_MAX;
    bsp_display_brightness_set((int)percent);
}

static void sync_brightness_ui(uint8_t percent)
{
    if (g_bright_label != NULL) {
        lv_label_set_text_fmt(g_bright_label, "%u%%", (unsigned)percent);
    }
    if (g_bright_value_label != NULL) {
        lv_label_set_text_fmt(g_bright_value_label, "%u%%", (unsigned)percent);
    }
    if (g_bright_slider != NULL) {
        g_modal_syncing = true;
        lv_slider_set_value(g_bright_slider, percent, LV_ANIM_OFF);
        g_modal_syncing = false;
    }
}

static void apply_brightness(uint8_t value, bool persist)
{
    if (value < FINDER_BRIGHTNESS_MIN) value = FINDER_BRIGHTNESS_MIN;
    if (value > FINDER_BRIGHTNESS_MAX) value = FINDER_BRIGHTNESS_MAX;
    g_brightness = value;
    if (persist) {
        finder_prefs_t p;
        finder_prefs_get(&p);
        p.brightness = value;
        finder_prefs_update(&p);
    }
    if (g_screen_on && !g_boot_backlight_pending) {
        set_backlight(value);
    }
    sync_brightness_ui(value);
}

static void format_exp_value(char *buf, size_t n, float ms)
{
    if (ms >= 1000.0f) {
        snprintf(buf, n, "%.2f s", (double)(ms / 1000.0f));
    } else {
        snprintf(buf, n, "%.1f ms", (double)ms);
    }
}

/* Gain is a dimensionless camera value (not a time), so it never gets a unit. */
static void format_gain_value(char *buf, size_t n, float value)
{
    snprintf(buf, n, "%.0f", (double)value);
}

static void format_exp_preset(char *buf, size_t n, float ms)
{
    if (ms >= 1000.0f) {
        float s = ms / 1000.0f;
        if (fabsf(s - roundf(s)) < 0.01f) {
            snprintf(buf, n, "%.0f s", (double)s);
        } else {
            snprintf(buf, n, "%.1f s", (double)s);
        }
    } else if (fabsf(ms - roundf(ms)) < 0.01f) {
        snprintf(buf, n, "%.0f ms", (double)ms);
    } else {
        snprintf(buf, n, "%.1f ms", (double)ms);
    }
}

static bool exp_preset_matches(float value, float preset)
{
    float tol = preset * 0.005f; /* 0.5%: never snap a non-preset value into a slot */
    if (tol < 0.1f) tol = 0.1f;
    return fabsf(value - preset) <= tol;
}

static void refresh_param_ui(void)
{
    if (g_param_modal == NULL) {
        return;
    }
    static app_state_t snap;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    snap = s_state;
    xSemaphoreGive(s_state_lock);
    const theme_palette_t *c = pal();
    if (g_param_kind == 1) {
        lv_label_set_text(g_param_title, "Exposure");
        char cur[48];
        if (snap.exp_avail) {
            char val[32];
            format_exp_value(val, sizeof(val), snap.exp_value);
            snprintf(cur, sizeof(cur), "Current: %s", val);
        } else {
            snprintf(cur, sizeof(cur), "Current: --");
        }
        lv_label_set_text(g_param_current, cur);
        /* Only exposure presets may be visible in this panel. */
        for (int i = 0; i < MAX_GAIN_PRESETS; i++) {
            lv_obj_add_flag(g_gain_btns[i], LV_OBJ_FLAG_HIDDEN);
        }
        for (int i = 0; i < MAX_PRESETS; i++) {
            if (i < snap.exp_n) {
                char label[24];
                format_exp_preset(label, sizeof(label), snap.exp_vals[i]);
                lv_label_set_text(g_exp_labels[i], label);
                lv_obj_remove_flag(g_exp_btns[i], LV_OBJ_FLAG_HIDDEN);
                bool active = snap.exp_avail && exp_preset_matches(snap.exp_value, snap.exp_vals[i]);
                lv_obj_set_style_bg_color(g_exp_btns[i], lv_color_hex(active ? c->btn_active : c->btn), 0);
            } else {
                lv_obj_add_flag(g_exp_btns[i], LV_OBJ_FLAG_HIDDEN);
            }
        }
    } else if (g_param_kind == 2) {
        if (snap.gain_range_known) {
            char gmin[16], gmax[16], title[48];
            format_gain_value(gmin, sizeof(gmin), snap.gain_min);
            format_gain_value(gmax, sizeof(gmax), snap.gain_max);
            snprintf(title, sizeof(title), "Gain (%s-%s)", gmin, gmax);
            lv_label_set_text(g_param_title, title);
        } else {
            lv_label_set_text(g_param_title, "Gain");
        }
        char cur[48];
        if (snap.gain_avail) {
            char gval[24];
            format_gain_value(gval, sizeof(gval), snap.gain_value);
            snprintf(cur, sizeof(cur), "Current: %s", gval);
        } else {
            snprintf(cur, sizeof(cur), "Current: --");
        }
        lv_label_set_text(g_param_current, cur);
        /* Only numeric gain presets may be visible in this panel. */
        for (int i = 0; i < MAX_PRESETS; i++) {
            lv_obj_add_flag(g_exp_btns[i], LV_OBJ_FLAG_HIDDEN);
        }
        for (int i = 0; i < MAX_GAIN_PRESETS; i++) {
            if (i < snap.gain_n) {
                char lbl[16];
                format_gain_value(lbl, sizeof(lbl), snap.gain_vals[i]);
                lv_label_set_text(g_gain_labels[i], lbl);
                lv_obj_remove_flag(g_gain_btns[i], LV_OBJ_FLAG_HIDDEN);
                bool active = snap.gain_avail && fabsf(snap.gain_value - snap.gain_vals[i]) < 0.5f;
                lv_obj_set_style_bg_color(g_gain_btns[i], lv_color_hex(active ? c->btn_active : c->btn), 0);
            } else {
                lv_obj_add_flag(g_gain_btns[i], LV_OBJ_FLAG_HIDDEN);
            }
        }
    }
}

static bool modal_any_open(void)
{
    bool settings = (g_modal != NULL) && !lv_obj_has_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
    bool overlay_page = (g_overlay_modal != NULL) &&
                        !lv_obj_has_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
    bool alignment = (g_alignment_modal != NULL) &&
                     !lv_obj_has_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN);
    bool view_page = (g_view_modal != NULL) &&
                     !lv_obj_has_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN);
    bool target_page = (g_target_modal != NULL) &&
                       !lv_obj_has_flag(g_target_modal, LV_OBJ_FLAG_HIDDEN);
    bool assist_page = solve_assist_modal_visible();
    bool camera_page = (g_camera_modal != NULL) &&
                       !lv_obj_has_flag(g_camera_modal, LV_OBJ_FLAG_HIDDEN);
    bool camera_picker = (g_camera_picker_modal != NULL) &&
                         !lv_obj_has_flag(g_camera_picker_modal, LV_OBJ_FLAG_HIDDEN);
    bool cam_confirm = (g_cam_confirm_modal != NULL) &&
                       !lv_obj_has_flag(g_cam_confirm_modal, LV_OBJ_FLAG_HIDDEN);
    bool startup = (g_startup_modal != NULL) &&
                   !lv_obj_has_flag(g_startup_modal, LV_OBJ_FLAG_HIDDEN);
#if FINDER_SIM_STOP_ENABLED
    bool sync_page = sync_modal_visible();
#else
    bool sync_page = false;
#endif
    bool sys_page = ((g_sys_modal != NULL) && !lv_obj_has_flag(g_sys_modal, LV_OBJ_FLAG_HIDDEN)) ||
                    camera_page || camera_picker || cam_confirm || startup || sync_page;
    return g_params_open || sys_page || settings || overlay_page || alignment ||
           view_page || target_page || assist_page;
}

static const uint16_t k_autooff_values[FINDER_AUTOOFF_OPTION_COUNT] = FINDER_AUTOOFF_TIMEOUTS_S;
static const char *const k_autooff_labels[FINDER_AUTOOFF_OPTION_COUNT] = {"OFF", "15s", "30s", "60s"};
static const char *const k_theme_labels[FINDER_PREFS_THEME_MAX + 1] = {"Day", "Dusk", "Night", "Deep Night"};

static void refresh_modal_ui(void)
{
    finder_prefs_t p;
    finder_prefs_get(&p);
    g_brightness = p.brightness;
    const theme_palette_t *c = pal();
    for (int i = 0; i <= FINDER_PREFS_THEME_MAX; i++) {
        if (g_theme_btns[i] != NULL) {
            lv_obj_set_style_bg_color(g_theme_btns[i],
                                      lv_color_hex(p.theme == (uint8_t)i ? c->btn_active : c->btn), 0);
        }
    }
    for (int i = 0; i < FINDER_AUTOOFF_OPTION_COUNT; i++) {
        if (g_autooff_btns[i] != NULL) {
            lv_obj_set_style_bg_color(g_autooff_btns[i],
                                      lv_color_hex(p.screen_timeout_s == k_autooff_values[i] ? c->btn_active : c->btn), 0);
        }
    }
    for (int i = 0; i <= FINDER_PREFS_DENSITY_MAX; i++) {
        if (g_overlay_density_btns[i] != NULL) {
            lv_obj_set_style_bg_color(g_overlay_density_btns[i],
                                      lv_color_hex(p.overlay_density == (uint8_t)i ? c->btn_active : c->btn), 0);
        }
    }
    if (g_mag_label != NULL) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        float mag = s_state.mag_limit;
        xSemaphoreGive(s_state_lock);
        lv_label_set_text_fmt(g_mag_label, "mag %.0f", mag);
    }
    if (g_overlay_summary != NULL) {
        static const char *const density_names[3] = {"Minimal", "Normal", "Explore"};
        static const int density_caps[3] = {3, 8, 32};
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        float mag = s_state.mag_limit;
        xSemaphoreGive(s_state_lock);
        uint8_t d = p.overlay_density <= FINDER_PREFS_DENSITY_MAX
                        ? p.overlay_density : FINDER_PREFS_DEFAULT_DENSITY;
        lv_label_set_text_fmt(g_overlay_summary, "%s (max %d) | mag <= %.1f",
                              density_names[d], density_caps[d], (double)mag);
    }
    sync_brightness_ui(p.brightness);
}

static void set_button_enabled(lv_obj_t *btn, bool enabled)
{
    if (btn == NULL) {
        return;
    }
    const theme_palette_t *c = pal();
    if (enabled) {
        lv_obj_remove_state(btn, LV_STATE_DISABLED);
    } else {
        lv_obj_add_state(btn, LV_STATE_DISABLED);
    }
    lv_obj_set_style_bg_color(btn, lv_color_hex(enabled ? c->btn_active : c->btn), 0);
    lv_obj_t *label = lv_obj_get_child(btn, 0);
    if (label != NULL) {
        lv_obj_set_style_text_color(label, lv_color_hex(enabled ? c->text : c->dim), 0);
    }
}

static void refresh_alignment_ui(void)
{
    if (g_alignment_modal == NULL || g_align_profile_label == NULL) {
        return;
    }
    static optics_status_t st;
    static optics_profile_t prof;
    memset(&st, 0, sizeof(st));
    memset(&prof, 0, sizeof(prof));
    bool have = optics_copy_active(&st, &prof);
    const theme_palette_t *c = pal();
    if (g_cal_panel != NULL && !g_calibrating) {
        lv_obj_set_style_bg_color(g_cal_panel, lv_color_hex(c->bg), 0);
    }

    static char line[200];
    if (st.parsed && st.count > 0) {
        snprintf(line, sizeof(line), "Profile %d/%d: %s",
                 st.active_index + 1, st.count,
                 st.active_name[0] != '\0' ? st.active_name : prof.name);
    } else if (st.error[0] != '\0') {
        snprintf(line, sizeof(line), "Profiles unavailable (%s)", st.error);
    } else {
        snprintf(line, sizeof(line), "Loading profiles...");
    }
    lv_label_set_text(g_align_profile_label, line);

    const char *state = have ? prof.state : "";
    if (state[0] == '\0' || strcmp(state, "unavailable") == 0) {
        state = st.active_state;
    }
    const char *reason = st.active_reason[0] != '\0' ? st.active_reason
                         : (have ? prof.reason : "");
    static char status[300];
    if (st.error[0] != '\0' && !st.parsed) {
        snprintf(status, sizeof(status), "Status: unavailable\n%s", st.error);
    } else if (strcmp(state, "calibrated") == 0 && st.active_point_valid) {
        snprintf(status, sizeof(status),
                 "Status: calibrated\nAxis %.1f, %.1f px in camera frame\nImage %dx%d | binning %s | ROI %d,%d %dx%d",
                 (double)st.active_x, (double)st.active_y,
                 st.current_w, st.current_h,
                 st.binning[0] != '\0' ? st.binning : "--",
                 st.roi_x, st.roi_y, st.roi_w, st.roi_h);
    } else if (strcmp(state, "confirmation_required") == 0) {
        snprintf(status, sizeof(status),
                 "Status: confirmation required\nReason: %s\nStored point is not used until camera/calibration is confirmed",
                 reason[0] != '\0' ? reason : "legacy or unverified camera identity");
    } else if (strcmp(state, "recalibration_required") == 0) {
        snprintf(status, sizeof(status),
                 "Status: recalibration required\nReason: %s\nStored point is not used until recalibrated",
                 reason[0] != '\0' ? reason : "geometry changed");
    } else if (strcmp(state, "uncalibrated") == 0) {
        snprintf(status, sizeof(status),
                 "Status: not calibrated\nReticle uses image center until calibrated");
    } else if (strcmp(state, "unavailable") == 0) {
        snprintf(status, sizeof(status),
                 "Status: unavailable\n%s",
                 st.active_message[0] != '\0' ? st.active_message
                                              : "Start live preview / camera in SharpCap");
    } else if (!have) {
        snprintf(status, sizeof(status), "Status: unavailable\nNo active optics profile");
    } else {
        snprintf(status, sizeof(status), "Status: %s\n%s",
                 state[0] != '\0' ? state : "unknown",
                 st.active_message[0] != '\0' ? st.active_message : "");
    }
    if (g_align_status_label != NULL) {
        lv_label_set_text(g_align_status_label, status);
    }

    static char detail[400];
    if (have && prof.calibrated) {
        snprintf(detail, sizeof(detail),
                 "Saved: %.1f, %.1f px | %s\nCamera: %s\nROI %d,%d %dx%d | bin %s | %s v%d",
                 (double)prof.stored_x, (double)prof.stored_y,
                 prof.calibrated_at[0] != '\0' ? prof.calibrated_at : "time unknown",
                 prof.camera[0] != '\0' ? prof.camera : "--",
                 prof.roi_x, prof.roi_y, prof.roi_w, prof.roi_h,
                 prof.binning[0] != '\0' ? prof.binning : "--",
                 prof.coord_sys[0] != '\0' ? prof.coord_sys : "camera_frame_px_v1",
                 prof.coord_version > 0 ? prof.coord_version : 1);
    } else if (st.have_current_geometry) {
        snprintf(detail, sizeof(detail),
                 "No saved calibration for this profile.\nCamera: %s\nImage %dx%d | ROI %d,%d %dx%d | bin %s",
                 st.camera[0] != '\0' ? st.camera : "--",
                 st.current_w, st.current_h,
                 st.roi_x, st.roi_y, st.roi_w, st.roi_h,
                 st.binning[0] != '\0' ? st.binning : "--");
    } else {
        snprintf(detail, sizeof(detail),
                 "No current camera geometry.\nStart live preview in SharpCap, then calibrate.");
    }
    if (g_align_detail_label != NULL) {
        lv_label_set_text(g_align_detail_label, detail);
    }
    if (g_align_message_label != NULL) {
        lv_label_set_text(g_align_message_label, g_align_message);
    }

    bool busy = optics_busy();
    bool can_calibrate = have && st.parsed && st.error[0] == '\0' &&
                         st.have_current_geometry && st.geometry_key[0] != '\0' && !busy;
    set_button_enabled(g_align_calibrate_btn, can_calibrate);
    set_button_enabled(g_align_reset_btn, have && prof.calibrated && !busy);
    set_button_enabled(g_align_prev_btn, st.parsed && st.count > 1 && !busy);
    set_button_enabled(g_align_next_btn, st.parsed && st.count > 1 && !busy);
    if (g_align_reset_btn != NULL && g_align_reset_armed) {
        lv_obj_set_style_bg_color(g_align_reset_btn, lv_color_hex(c->btn_active), 0);
    }
}

static void apply_theme_static(void)
{
    const theme_palette_t *p = pal();
    lv_obj_t *scr = lv_screen_active();
    if (scr != NULL) {
        lv_obj_set_style_bg_color(scr, lv_color_hex(p->bg), LV_PART_MAIN);
        lv_obj_set_style_bg_opa(scr, LV_OPA_COVER, LV_PART_MAIN);
    }
    if (g_status_bar != NULL) {
        lv_obj_set_style_bg_color(g_status_bar, lv_color_hex(p->panel), 0);
    }
    if (g_dock != NULL) {
        lv_obj_set_style_bg_color(g_dock, lv_color_hex(p->bg), 0);
    }
    if (g_preview != NULL) {
        lv_obj_set_style_bg_color(g_preview, lv_color_hex(0x000000), 0);
    }
    if (g_modal != NULL) {
        lv_obj_set_style_bg_color(g_modal, lv_color_hex(p->bg), 0);
    }
    if (g_modal_panel != NULL) {
        lv_obj_set_style_bg_color(g_modal_panel, lv_color_hex(p->panel), 0);
        lv_obj_set_style_border_color(g_modal_panel, lv_color_hex(p->border), 0);
    }
    if (g_param_modal != NULL) {
        lv_obj_set_style_bg_color(g_param_modal, lv_color_hex(p->bg), 0);
    }
    if (g_param_panel != NULL) {
        lv_obj_set_style_bg_color(g_param_panel, lv_color_hex(p->panel), 0);
        lv_obj_set_style_border_color(g_param_panel, lv_color_hex(p->border), 0);
    }
    if (g_overlay_modal != NULL) {
        lv_obj_set_style_bg_color(g_overlay_modal, lv_color_hex(p->bg), 0);
    }
    if (g_overlay_panel != NULL) {
        lv_obj_set_style_bg_color(g_overlay_panel, lv_color_hex(p->panel), 0);
        lv_obj_set_style_border_color(g_overlay_panel, lv_color_hex(p->border), 0);
    }
    if (g_alignment_modal != NULL) {
        lv_obj_set_style_bg_color(g_alignment_modal, lv_color_hex(p->bg), 0);
    }
    if (g_alignment_panel != NULL) {
        lv_obj_set_style_bg_color(g_alignment_panel, lv_color_hex(p->panel), 0);
        lv_obj_set_style_border_color(g_alignment_panel, lv_color_hex(p->border), 0);
    }
    if (g_cal_panel != NULL) {
        lv_obj_set_style_bg_color(g_cal_panel, lv_color_hex(p->bg), 0);
    }
    if (g_view_modal != NULL) {
        lv_obj_set_style_bg_color(g_view_modal, lv_color_hex(p->bg), 0);
    }
    if (g_view_panel != NULL) {
        lv_obj_set_style_bg_color(g_view_panel, lv_color_hex(p->panel), 0);
        lv_obj_set_style_border_color(g_view_panel, lv_color_hex(p->border), 0);
    }
    if (g_sys_modal != NULL) {
        lv_obj_set_style_bg_color(g_sys_modal, lv_color_hex(p->bg), 0);
    }
    if (g_sys_panel != NULL) {
        lv_obj_set_style_bg_color(g_sys_panel, lv_color_hex(p->panel), 0);
        lv_obj_set_style_border_color(g_sys_panel, lv_color_hex(p->border), 0);
    }
    if (g_cam_pick_panel != NULL) {
        lv_obj_set_style_bg_color(g_cam_pick_panel, lv_color_hex(p->bg), 0);
    }
    if (g_camera_modal != NULL) {
        lv_obj_set_style_bg_color(g_camera_modal, lv_color_hex(p->bg), 0);
    }
    if (g_camera_panel != NULL) {
        lv_obj_set_style_bg_color(g_camera_panel, lv_color_hex(p->panel), 0);
        lv_obj_set_style_border_color(g_camera_panel, lv_color_hex(p->border), 0);
    }
    if (g_camera_picker_modal != NULL) {
        lv_obj_set_style_bg_color(g_camera_picker_modal, lv_color_hex(p->bg), 0);
    }
    if (g_camera_picker_panel != NULL) {
        lv_obj_set_style_bg_color(g_camera_picker_panel, lv_color_hex(p->panel), 0);
        lv_obj_set_style_border_color(g_camera_picker_panel, lv_color_hex(p->border), 0);
    }
    if (g_cam_confirm_modal != NULL) {
        lv_obj_set_style_bg_color(g_cam_confirm_modal, lv_color_hex(p->bg), 0);
    }
    if (g_cam_confirm_panel != NULL) {
        lv_obj_set_style_bg_color(g_cam_confirm_panel, lv_color_hex(p->panel), 0);
        lv_obj_set_style_border_color(g_cam_confirm_panel, lv_color_hex(p->border), 0);
    }
    if (g_startup_modal != NULL) {
        lv_obj_set_style_bg_color(g_startup_modal, lv_color_hex(p->bg), 0);
    }
    if (g_startup_panel != NULL) {
        lv_obj_set_style_bg_color(g_startup_panel, lv_color_hex(p->panel), 0);
        lv_obj_set_style_border_color(g_startup_panel, lv_color_hex(p->border), 0);
    }
    if (g_target_modal != NULL) {
        lv_obj_set_style_bg_color(g_target_modal, lv_color_hex(p->bg), 0);
    }
    if (g_target_panel != NULL) {
        lv_obj_set_style_bg_color(g_target_panel, lv_color_hex(p->panel), 0);
        lv_obj_set_style_border_color(g_target_panel, lv_color_hex(p->border), 0);
    }
    if (g_assist_modal != NULL) {
        lv_obj_set_style_bg_color(g_assist_modal, lv_color_hex(p->bg), 0);
    }
    if (g_assist_panel != NULL) {
        lv_obj_set_style_bg_color(g_assist_panel, lv_color_hex(p->panel), 0);
        lv_obj_set_style_border_color(g_assist_panel, lv_color_hex(p->border), 0);
    }
    for (int i = 0; i < FINDER_RETICLE_MAX_RINGS; i++) {
        if (g_ring_labels[i] != NULL) {
            lv_obj_set_style_text_color(g_ring_labels[i],
                lv_color_hex(g_ring_estimated ? p->accent : p->ring), 0);
        }
    }
    if (g_reticle_layer != NULL) {
        lv_obj_invalidate(g_reticle_layer);
    }
    /* Calibration candidate marker follows the accent colour. */
    lv_obj_t *cal_objs[7] = {g_cal_ring, g_cal_dot, g_cal_h1, g_cal_h2, g_cal_v1, g_cal_v2, NULL};
    for (int i = 0; i < 6; i++) {
        if (cal_objs[i] != NULL) {
            lv_obj_set_style_bg_color(cal_objs[i], lv_color_hex(p->accent), 0);
            lv_obj_set_style_border_color(cal_objs[i], lv_color_hex(p->accent), 0);
        }
    }
    /* Reticle follows the active theme palette (pure red in Night themes). */
    lv_obj_t *rets[4] = {g_ret_h1, g_ret_h2, g_ret_v1, g_ret_v2};
    for (int i = 0; i < 4; i++) {
        if (rets[i] != NULL) {
            lv_obj_set_style_bg_color(rets[i], lv_color_hex(p->reticle), 0);
            lv_obj_set_style_border_color(rets[i], lv_color_hex(p->reticle), 0);
        }
    }
    for (int i = 0; i < MAX_TARGETS; i++) {
        if (g_dots[i] != NULL) {
            lv_obj_set_style_border_color(g_dots[i], lv_color_hex(p->overlay), 0);
        }
        if (g_labels[i] != NULL) {
            lv_obj_set_style_text_color(g_labels[i], lv_color_hex(p->overlay), 0);
        }
    }
    for (int i = 0; i < g_btn_reg_n; i++) {
        lv_obj_t *btn = g_btn_reg[i];
        lv_obj_set_style_bg_color(btn, lv_color_hex(p->btn), 0);
        lv_obj_set_style_bg_color(btn, lv_color_hex(p->btn_pressed), LV_STATE_PRESSED);
        lv_obj_set_style_bg_color(btn, lv_color_hex(p->btn), LV_STATE_DISABLED);
        lv_obj_t *label = lv_obj_get_child(btn, 0);
        if (label != NULL) {
            lv_obj_set_style_text_color(label, lv_color_hex(p->text), 0);
            lv_obj_set_style_text_color(label, lv_color_hex(p->text), LV_STATE_PRESSED);
            lv_obj_set_style_text_color(label, lv_color_hex(p->dim), LV_STATE_DISABLED);
        }
    }
    for (int i = 0; i < g_lbl_reg_n; i++) {
        if (g_lbl_reg[i] != NULL) {
            lv_obj_set_style_text_color(g_lbl_reg[i], lv_color_hex(role_color(g_lbl_role[i])), 0);
        }
    }
    /* Phase 08 lock highlight/chip follow theme (pure red in Night/Deep). */
    if (g_lock_circle != NULL) {
        lv_obj_set_style_border_color(g_lock_circle, lv_color_hex(p->info), 0);
    }
    for (int i = 0; i < 8; i++) {
        if (g_lock_arms[i] != NULL) {
            lv_obj_set_style_bg_color(g_lock_arms[i], lv_color_hex(p->info), 0);
        }
    }
    if (g_lock_label != NULL) {
        lv_obj_set_style_text_color(g_lock_label, lv_color_hex(p->info), 0);
        lv_obj_set_style_bg_color(g_lock_label, lv_color_hex(p->bg), 0);
    }
    if (g_lock_chip != NULL) {
        lv_obj_set_style_bg_color(g_lock_chip, lv_color_hex(p->panel), 0);
        lv_obj_set_style_bg_color(g_lock_chip, lv_color_hex(p->btn_pressed), LV_STATE_PRESSED);
        lv_obj_set_style_border_width(g_lock_chip, 1, 0);
        lv_obj_set_style_border_color(g_lock_chip, lv_color_hex(p->info), 0);
        lv_obj_t *cl = lv_obj_get_child(g_lock_chip, 0);
        if (cl != NULL) {
            lv_obj_set_style_text_color(cl, lv_color_hex(p->info), 0);
            lv_obj_set_style_text_color(cl, lv_color_hex(p->info), LV_STATE_PRESSED);
        }
    }
    if (g_bright_slider != NULL) {
        lv_obj_set_style_bg_color(g_bright_slider, lv_color_hex(p->slider_track), LV_PART_MAIN);
        lv_obj_set_style_bg_color(g_bright_slider, lv_color_hex(p->accent), LV_PART_INDICATOR);
        lv_obj_set_style_bg_color(g_bright_slider, lv_color_hex(p->slider_knob), LV_PART_KNOB);
        lv_obj_set_style_border_color(g_bright_slider, lv_color_hex(p->border), LV_PART_KNOB);
    }
    if (g_sleep_overlay != NULL) {
        lv_obj_set_style_bg_color(g_sleep_overlay, lv_color_hex(0x000000), 0);
    }
}

static void apply_theme(uint8_t theme, bool reset_brightness)
{
    if (theme > FINDER_PREFS_THEME_MAX) theme = FINDER_PREFS_DEFAULT_THEME;
    g_theme = theme;
    s_preview_force_gen++;
    finder_prefs_t p;
    finder_prefs_get(&p);
    p.theme = theme;
    if (reset_brightness) {
        p.brightness = finder_prefs_theme_brightness(theme);
    }
    finder_prefs_update(&p);
    g_brightness = p.brightness;
    apply_theme_static();
    if (g_screen_on && !g_boot_backlight_pending) {
        set_backlight(g_brightness);
    }
    refresh_modal_ui();
    refresh_param_ui();
    refresh_alignment_ui();
    refresh_view_modal_ui();
    lv_obj_t *scr = lv_screen_active();
    if (scr != NULL) {
        lv_obj_invalidate(scr);
    }
    ESP_LOGI(FINDER_TAG_UI, "theme %u brightness %u%%", (unsigned)g_theme, (unsigned)g_brightness);
}

static void screen_sleep(void)
{
    if (!g_screen_on) {
        return;
    }
    g_screen_on = false;
    g_sleep_need_release = (bsp_touch_raw_count() > 0);
    g_wake_swallow = false;
    g_lp_candidate = false;
    g_touch_active = false;
    g_preview_touch = false;
    g_drag_active = false;
    g_pinch_active = false;
    g_pinch_to_single = false;
    finder_tap_reset(&g_tap);
    bsp_display_brightness_set(0);
    if (g_sleep_overlay != NULL) {
        lv_obj_remove_flag(g_sleep_overlay, LV_OBJ_FLAG_HIDDEN);
    }
#if FINDER_SIM_STOP_ENABLED
    if (g_stop_btn != NULL) {
        lv_obj_add_flag(g_stop_btn, LV_OBJ_FLAG_HIDDEN);
    }
    /* Hidden: no hit, no STOP action.  Sleep is a page switch: new
     * generation, press edges dropped, hit revoked at once. */
    stop_page_generation_bump();
    stop_scan_reset_edges();
    g_stop_in.screen_on = false;
    g_stop_in.wake_settled = false;
    g_stop_in.control_ready = false;
    g_stop_view_valid = false;
    finder_stop_touch_reset(&g_stop_touch);
#endif
    ESP_LOGI(FINDER_TAG_UI, "screen off (backlight 0%%)");
}

static void screen_wake(void)
{
    g_screen_on = true;
    g_wake_swallow = true;
    g_wake_refresh = true;
    s_preview_force_gen++;
    g_touch_active = false;
    g_preview_touch = false;
    g_drag_active = false;
    g_pinch_active = false;
    g_pinch_to_single = false;
    finder_tap_reset(&g_tap);
    g_last_activity_tick = lv_tick_get();
    if (!g_boot_backlight_pending) {
        set_backlight(g_brightness);
    }
#if FINDER_SIM_STOP_ENABLED
    /* New page generation.  While the wake finger is down (g_wake_swallow)
     * STOP is not hit-enabled and never triggers; once it lifts, the latch
     * is reset before the first visible STOP frame, so a finger still held
     * from before must lift and press again. */
    stop_page_generation_bump();
    stop_scan_reset_edges();
    g_stop_view_valid = false;
    g_stop_in.screen_on = true;
    g_stop_in.wake_settled = false;
    g_stop_in.control_ready = false;
    finder_stop_touch_reset(&g_stop_touch);
#endif
    ESP_LOGI(FINDER_TAG_UI, "screen wake (backlight %u%%)", (unsigned)g_brightness);
}

static bool status_point_on_control(int x, int y)
{
    if (g_immersive) {
        return false;
    }
#if FINDER_SIM_STOP_ENABLED
    /* Shared STOP judgement: the visible STOP rectangle on lv_layer_top()
     * (y 2..82, below the old 52 px status bar) is never a long-press-to-
     * sleep target.  A hidden STOP has no hit and no exclusion. */
    if (finder_stop_hit_test(&g_stop_in, x, y)) {
        return true;
    }
#endif
    if (y < FINDER_STATUS_BTN_Y || y > FINDER_STATUS_BTN_Y + FINDER_STATUS_BTN_H) {
        return false;
    }
    return (x >= FINDER_EXP_BTN_X && x <= FINDER_EXP_BTN_X + FINDER_EXP_BTN_W) ||
           (x >= FINDER_GAIN_BTN_X && x <= FINDER_GAIN_BTN_X + FINDER_GAIN_BTN_W);
}

static void bright_adjust_cb(lv_event_t *e)
{
    int delta = (int)(intptr_t)lv_obj_get_user_data(lv_event_get_target(e));
    int next = (int)g_brightness + delta;
    if (next < FINDER_BRIGHTNESS_MIN) next = FINDER_BRIGHTNESS_MIN;
    if (next > FINDER_BRIGHTNESS_MAX) next = FINDER_BRIGHTNESS_MAX;
    apply_brightness((uint8_t)next, true);
    g_last_activity_tick = lv_tick_get();
}

static void theme_btn_cb(lv_event_t *e)
{
    uint8_t idx = (uint8_t)(intptr_t)lv_obj_get_user_data(lv_event_get_target(e));
    apply_theme(idx, true);
    g_last_activity_tick = lv_tick_get();
}

static void autooff_btn_cb(lv_event_t *e)
{
    uint8_t idx = (uint8_t)(intptr_t)lv_obj_get_user_data(lv_event_get_target(e));
    if (idx >= FINDER_AUTOOFF_OPTION_COUNT) {
        return;
    }
    finder_prefs_t p;
    finder_prefs_get(&p);
    p.screen_timeout_s = k_autooff_values[idx];
    finder_prefs_update(&p);
    refresh_modal_ui();
    g_last_activity_tick = lv_tick_get();
}

static const char *reticle_feedback_text(uint8_t mode)
{
    switch (mode) {
    case FINDER_PREFS_RETICLE_CROSSHAIR: return "Crosshair";
    case FINDER_PREFS_RETICLE_TELRAD:    return "Telrad 0.5\xC2\xB0 / 2\xC2\xB0 / 4\xC2\xB0";
    case FINDER_PREFS_RETICLE_PRECISION: return "Precision 0.25\xC2\xB0 / 0.5\xC2\xB0 / 1\xC2\xB0";
    case FINDER_PREFS_RETICLE_OFF:
    default:                             return "Reticle off";
    }
}

/* Short-press cycle: OFF -> CROSSHAIR -> TELRAD -> PRECISION -> OFF.
 * Uses the existing debounced display-prefs persistence; never writes flash
 * on every tap and never opens a modal or requires Settings. */
static void reticle_cycle_cb(lv_event_t *e)
{
    (void)e;
    if (g_calibrating) {
        return;
    }
    finder_prefs_t p;
    finder_prefs_get(&p);
    uint8_t mode = p.reticle_mode <= FINDER_PREFS_RETICLE_MAX
                       ? p.reticle_mode : FINDER_PREFS_DEFAULT_RETICLE;
    mode = (uint8_t)((mode + 1u) % (FINDER_PREFS_RETICLE_MAX + 1u));
    p.reticle_mode = mode;
    finder_prefs_update(&p);
    snprintf(g_reticle_feedback, sizeof(g_reticle_feedback), "%s",
             reticle_feedback_text(mode));
    g_reticle_feedback_until_tick = lv_tick_get() + FINDER_RETICLE_FEEDBACK_MS;
    g_last_activity_tick = lv_tick_get();
    FINDER_LOGD(FINDER_TAG_UI, "reticle mode %u", (unsigned)mode);
}

static void bright_slider_cb(lv_event_t *e)
{
    if (g_modal_syncing) {
        return;
    }
    int v = (int)lv_slider_get_value(lv_event_get_target(e));
    apply_brightness((uint8_t)v, true);
    g_last_activity_tick = lv_tick_get();
}

static void settings_open_cb(lv_event_t *e)
{
    (void)e;
    g_params_open = false;
    g_param_kind = 0;
    g_preview_pause = true;
    if (g_param_modal != NULL) {
        lv_obj_add_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_overlay_modal != NULL) {
        lv_obj_add_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_alignment_modal != NULL) {
        lv_obj_add_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_view_modal != NULL) {
        lv_obj_add_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_sys_modal != NULL) {
        lv_obj_add_flag(g_sys_modal, LV_OBJ_FLAG_HIDDEN);
    }
    s_sys_open = false;
    target_modal_hide_only();
    g_align_reset_armed = false;
    finder_tap_reset(&g_tap);
    g_modal_open = true;
    refresh_modal_ui();
    if (g_modal != NULL) {
        lv_obj_remove_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_modal);
    }
    g_last_activity_tick = lv_tick_get();
}

static void modal_close_cb(lv_event_t *e)
{
    (void)e;
    if (g_modal != NULL) {
        lv_obj_add_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_overlay_modal != NULL) {
        lv_obj_add_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_alignment_modal != NULL) {
        lv_obj_add_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_view_modal != NULL) {
        lv_obj_add_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_sys_modal != NULL) {
        lv_obj_add_flag(g_sys_modal, LV_OBJ_FLAG_HIDDEN);
    }
    s_sys_open = false;
    target_modal_hide_only();
    g_align_reset_armed = false;
    g_preview_pause = g_params_open;
    g_modal_open = modal_any_open();
    finder_tap_reset(&g_tap);
    g_last_activity_tick = lv_tick_get();
}

static void overlay_page_open_cb(lv_event_t *e)
{
    (void)e;
    if (g_modal != NULL) {
        lv_obj_add_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_alignment_modal != NULL) {
        lv_obj_add_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_view_modal != NULL) {
        lv_obj_add_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN);
    }
    target_modal_hide_only();
    g_preview_pause = true;
    g_modal_open = true;
    finder_tap_reset(&g_tap);
    refresh_modal_ui();
    if (g_overlay_modal != NULL) {
        lv_obj_remove_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_overlay_modal);
    }
    g_last_activity_tick = lv_tick_get();
}

static void overlay_page_back_cb(lv_event_t *e)
{
    (void)e;
    if (g_overlay_modal != NULL) {
        lv_obj_add_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
    }
    g_preview_pause = true;
    g_modal_open = true;
    finder_tap_reset(&g_tap);
    refresh_modal_ui();
    if (g_modal != NULL) {
        lv_obj_remove_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_modal);
    }
    g_last_activity_tick = lv_tick_get();
}

static void overlay_density_cb(lv_event_t *e)
{
    uint8_t idx = (uint8_t)(intptr_t)lv_obj_get_user_data(lv_event_get_target(e));
    if (idx > FINDER_PREFS_DENSITY_MAX) {
        return;
    }
    finder_prefs_t p;
    finder_prefs_get(&p);
    p.overlay_density = idx;
    finder_prefs_update(&p);
    refresh_modal_ui();
    g_last_activity_tick = lv_tick_get();
}

static void reset_view_cb(lv_event_t *e)
{
    (void)e;
    apply_zoom(1.0f);
    g_pan_x = 0.0f;
    g_pan_y = 0.0f;
    g_last_activity_tick = lv_tick_get();
    FINDER_LOGD(FINDER_TAG_UI, "reset view");
}

static void open_param(uint8_t kind)
{
    if (g_calibrating) {
        return;
    }
    if (!camera_controls_ready()) {
        state_set_message("Select a camera first");
        return;
    }
    g_params_open = true;
    g_param_kind = kind;
    g_preview_pause = true;
    if (g_modal != NULL) {
        lv_obj_add_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_alignment_modal != NULL) {
        lv_obj_add_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_view_modal != NULL) {
        lv_obj_add_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN);
    }
    target_modal_hide_only();
    finder_tap_reset(&g_tap);
    g_modal_open = true;
    refresh_param_ui();
    if (g_param_modal != NULL) {
        lv_obj_remove_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_param_modal);
    }
    g_last_activity_tick = lv_tick_get();
}

static void exp_open_cb(lv_event_t *e) { (void)e; open_param(1); }
static void gain_open_cb(lv_event_t *e) { (void)e; open_param(2); }

static void param_close_cb(lv_event_t *e)
{
    (void)e;
    /* Explicit close only hides the panel; it never writes camera params. */
    if (g_param_modal != NULL) {
        lv_obj_add_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);
    }
    g_params_open = false;
    g_param_kind = 0;
    g_preview_pause = (g_modal != NULL) && !lv_obj_has_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
    g_modal_open = modal_any_open();
    finder_tap_reset(&g_tap);
    g_last_activity_tick = lv_tick_get();
}

static void toggle_immersive(void)
{
    if (g_calibrating) {
        return;
    }
    g_immersive = !g_immersive;
    g_lp_candidate = false;
    /* Phase 15R4A-4: the viewport changes with the mode; a gesture that
     * started on the old layout must not continue on the new one. */
    g_preview_touch = false;
    g_drag_active = false;
    g_pinch_active = false;
    g_pinch_to_single = false;
    finder_tap_reset(&g_tap);
#if FINDER_SIM_STOP_ENABLED
    /* Page switch: new page generation, STOP hit revoked and pending press
     * edges dropped at once.  The stored layout is applied at the end of
     * this UI tick (stop_ui_refresh -> stop_immersive_toggle_apply), so a
     * contact held across the switch can only latch, never trigger. */
    g_stop_apply_pending = true;
    stop_ui_layout_request();
    return;
#else
    if (g_immersive) {
        if (g_status_bar != NULL) lv_obj_add_flag(g_status_bar, LV_OBJ_FLAG_HIDDEN);
        if (g_dock != NULL) lv_obj_add_flag(g_dock, LV_OBJ_FLAG_HIDDEN);
        if (g_zoom_in_btn != NULL) lv_obj_add_flag(g_zoom_in_btn, LV_OBJ_FLAG_HIDDEN);
        if (g_zoom_out_btn != NULL) lv_obj_add_flag(g_zoom_out_btn, LV_OBJ_FLAG_HIDDEN);
        g_view_h = SCREEN_H;
        lv_obj_set_pos(g_preview, 0, 0);
        lv_obj_set_size(g_preview, SCREEN_W, SCREEN_H);
        if (g_reticle_layer != NULL) {
            lv_obj_set_pos(g_reticle_layer, 0, 0);
            lv_obj_set_size(g_reticle_layer, SCREEN_W, SCREEN_H);
        }
        if (g_reticle_btn != NULL) {
            lv_obj_add_flag(g_reticle_btn, LV_OBJ_FLAG_HIDDEN);
        }
    } else {
        g_view_h = PREVIEW_H;
        if (g_status_bar != NULL) lv_obj_remove_flag(g_status_bar, LV_OBJ_FLAG_HIDDEN);
        if (g_dock != NULL) lv_obj_remove_flag(g_dock, LV_OBJ_FLAG_HIDDEN);
        if (g_zoom_in_btn != NULL) lv_obj_remove_flag(g_zoom_in_btn, LV_OBJ_FLAG_HIDDEN);
        if (g_zoom_out_btn != NULL) lv_obj_remove_flag(g_zoom_out_btn, LV_OBJ_FLAG_HIDDEN);
        lv_obj_set_pos(g_preview, 0, STATUS_H);
        lv_obj_set_size(g_preview, SCREEN_W, PREVIEW_H);
        if (g_reticle_layer != NULL) {
            lv_obj_set_pos(g_reticle_layer, 0, 0);
            lv_obj_set_size(g_reticle_layer, SCREEN_W, g_view_h);
        }
        if (g_reticle_btn != NULL) {
            lv_obj_remove_flag(g_reticle_btn, LV_OBJ_FLAG_HIDDEN);
        }
    }
    if (g_reticle_layer != NULL) {
        lv_obj_invalidate(g_reticle_layer);
    }
    FINDER_LOGD(FINDER_TAG_UI, "immersive %d", (int)g_immersive);
#endif
}

#if FINDER_SIM_STOP_ENABLED
/* Hide/show the page chrome for the page state the touch frame planned.
 * 1 = immersive (status strip, page container g_dock and +/- zoom hidden;
 * the preview fills y 84..720).  0 = normal (strip at y 84..136, preview
 * y 136..720, dock rows y 676..720, zoom buttons visible below STOP). */
static void stop_layout_hide_page(int state)
{
    g_stop_layout_hidden_done = state;
    if (state & 1) {
        if (g_status_bar != NULL) lv_obj_add_flag(g_status_bar, LV_OBJ_FLAG_HIDDEN);
        if (g_dock != NULL) lv_obj_add_flag(g_dock, LV_OBJ_FLAG_HIDDEN);
        if (g_zoom_in_btn != NULL) lv_obj_add_flag(g_zoom_in_btn, LV_OBJ_FLAG_HIDDEN);
        if (g_zoom_out_btn != NULL) lv_obj_add_flag(g_zoom_out_btn, LV_OBJ_FLAG_HIDDEN);
        if (g_reticle_btn != NULL) lv_obj_add_flag(g_reticle_btn, LV_OBJ_FLAG_HIDDEN);
    } else {
        if (g_status_bar != NULL) lv_obj_remove_flag(g_status_bar, LV_OBJ_FLAG_HIDDEN);
        if (g_dock != NULL) lv_obj_remove_flag(g_dock, LV_OBJ_FLAG_HIDDEN);
        if (g_zoom_in_btn != NULL) lv_obj_remove_flag(g_zoom_in_btn, LV_OBJ_FLAG_HIDDEN);
        if (g_zoom_out_btn != NULL) lv_obj_remove_flag(g_zoom_out_btn, LV_OBJ_FLAG_HIDDEN);
        if (g_reticle_btn != NULL) lv_obj_remove_flag(g_reticle_btn, LV_OBJ_FLAG_HIDDEN);
    }
}

static void stop_immersive_toggle_apply(void)
{
    int page_state = stop_layout_want_state();
    stop_layout_hide_page(page_state);
    stop_layout_apply_now();
    if (g_reticle_layer != NULL) {
        lv_obj_invalidate(g_reticle_layer);
    }
    stop_ui_refresh();
    if (g_stop_btn != NULL) {
        lv_obj_move_foreground(g_stop_btn);
    }
    FINDER_LOGD(FINDER_TAG_UI, "immersive %d", (int)g_immersive);
}
#endif


#if FINDER_SIM_STOP_ENABLED
/* Phase 15R4A-4: the effective viewport rectangle of the preview for the
 * current page (status strip, preview, dock row), identical to the geometry
 * stop_layout_apply_now() places the objects at:
 *   normal     preview y 136..592  (dock row 592..720, status strip 84..136)
 *   immersive  preview y 84..720   (status strip and dock row hidden)
 * Returns false before the layout has been applied. */
static bool preview_viewport_now(int *x0, int *y0, int *x1, int *y1)
{
    if (s_stop_layout_done < 0) {
        return false;
    }
    bool imm = (s_stop_layout_done & 1) != 0;
    *x0 = 0;
    *x1 = SCREEN_W;
    *y0 = imm ? FINDER_STOP_SHIFT_Y : FINDER_STOP_SHIFT_Y + STATUS_H;
    *y1 = imm ? SCREEN_H : DOCK_Y;
    return *y1 > *y0;
}
#endif

/* Phase 15R4A-4: a point on the live preview (not chrome, not STOP, not the
 * Sync entry, already inside the effective preview viewport).  Shared by
 * preview gestures and by the calibration picker so a contact that hit-test
 * says is on a non-preview object can never place a calibration point. */
static bool preview_point_hits_control(int x, int y)
{
#if FINDER_SIM_STOP_ENABLED
    if (finder_stop_hit_test(&g_stop_in, x, y)) {
        return true;
    }
    /* The Sync entry is an LVGL button child of the screen (screen rect
     * FINDER_SYNC_ENTRY_*); only when it is shown. */
    if (g_sync_entry_btn != NULL &&
        !lv_obj_has_flag(g_sync_entry_btn, LV_OBJ_FLAG_HIDDEN) &&
        finder_sync_entry_rect_contains(x, y)) {
        return true;
    }
#endif
    if (g_lock_chip_rect_visible &&
        x >= g_lock_chip_rect_x && x < g_lock_chip_rect_x + g_lock_chip_rect_w &&
        y >= g_lock_chip_rect_y && y < g_lock_chip_rect_y + g_lock_chip_rect_h) {
        return true;   /* chip is an LVGL button (open locked detail) */
    }
#if FINDER_SIM_STOP_ENABLED
    /* Immersive hides the +/- zoom buttons and the RETICLE chip (they are
     * children of the preview but not shown). */
    bool zoom_visible = g_zoom_in_btn != NULL &&
                        !lv_obj_has_flag(g_zoom_in_btn, LV_OBJ_FLAG_HIDDEN);
    bool ret_visible = g_reticle_btn != NULL &&
                       !lv_obj_has_flag(g_reticle_btn, LV_OBJ_FLAG_HIDDEN);
    int vy0 = (s_stop_layout_done < 0) ? (g_immersive ? FINDER_STOP_SHIFT_Y
                                                      : FINDER_STOP_SHIFT_Y + STATUS_H)
                                       : ((s_stop_layout_done & 1) ? FINDER_STOP_SHIFT_Y
                                                                  : FINDER_STOP_SHIFT_Y + STATUS_H);
    if (zoom_visible &&
        x >= FINDER_ZOOM_BTN_X && x < FINDER_ZOOM_BTN_X + FINDER_ZOOM_BTN_SIZE &&
        y >= vy0 + 10 + FINDER_STOP_ZOOM_DY &&
        y < vy0 + 10 + FINDER_STOP_ZOOM_DY + FINDER_ZOOM_BTN_SIZE) {
        return true;
    }
    if (zoom_visible) {
        /* zoom guard column around the +/- buttons. */
        int zg_top = vy0 + 10 + FINDER_STOP_ZOOM_DY;
        int zg_bot = vy0 + 76 + FINDER_STOP_ZOOM_DY + FINDER_ZOOM_BTN_SIZE;
        if (x >= FINDER_ZOOM_GUARD_X && y >= zg_top - 8 && y < zg_bot + 8) {
            return true;
        }
    }
    if (ret_visible) {
        int rx0 = FINDER_RETICLE_BTN_X;
        int ry0 = vy0 + FINDER_RETICLE_BTN_Y;
        if (x >= rx0 && x < rx0 + FINDER_RETICLE_BTN_W &&
            y >= ry0 && y < ry0 + FINDER_RETICLE_BTN_H) {
            return true;
        }
    }
#else
    if (!g_immersive) {
        if (x >= FINDER_ZOOM_GUARD_X && y < FINDER_ZOOM_GUARD_Y) {
            return true;
        }
        if (g_reticle_btn != NULL && !lv_obj_has_flag(g_reticle_btn, LV_OBJ_FLAG_HIDDEN) &&
            x >= FINDER_RETICLE_BTN_X && x < FINDER_RETICLE_BTN_X + FINDER_RETICLE_BTN_W &&
            y >= STATUS_H + FINDER_RETICLE_BTN_Y &&
            y < STATUS_H + FINDER_RETICLE_BTN_Y + FINDER_RETICLE_BTN_H) {
            return true;
        }
    }
#endif
    return false;
}

static bool preview_point_allowed(int x, int y)
{
    if (g_modal_open) {
        return false;
    }
    if (s_camera_overlay_visible || s_startup_ui_visible) {
        return false;
    }
    if (preview_point_hits_control(x, y)) {
        return false;
    }
#if FINDER_SIM_STOP_ENABLED
    /* Phase 15R4A-4: the preview viewport is the one the layout applied; the
     * status strip (normal), the dock row (normal), the STOP band and the
     * screen area outside the preview are never preview/calibration points. */
    int vx0 = 0, vy0 = 0, vx1 = 0, vy1 = 0;
    if (!preview_viewport_now(&vx0, &vy0, &vx1, &vy1)) {
        return false;
    }
    return x >= vx0 && x < vx1 && y >= vy0 && y < vy1;
#else
    if (y < (g_immersive ? 0 : STATUS_H) || y >= (g_immersive ? SCREEN_H : DOCK_Y)) {
        return false;
    }
    return true;
#endif
}

static void alignment_page_open_cb(lv_event_t *e);
static void view_page_open_cb(lv_event_t *e);

static void handle_tap_event(finder_tap_event_t ev)
{
    if (ev == FINDER_TAP_NONE || g_modal_open || g_calibrating || !g_screen_on ||
        g_wake_swallow) {
        return;
    }
    if (ev == FINDER_TAP_SINGLE) {
        /* Single tap selects a visible overlay target only when the tap hits
         * its label or enlarged marker area; blank preview still toggles
         * immersive mode.  Ambiguous hits open a candidate list. */
        if (!target_lock_handle_single_tap(g_tap.first_x, g_tap.first_y)) {
            toggle_immersive();
        }
    } else if (ev == FINDER_TAP_DOUBLE) {
        apply_zoom((g_zoom > 1.2f) ? FINDER_ZOOM_MIN : FINDER_DOUBLE_TAP_ZOOM);
        g_pan_x = 0.0f;
        g_pan_y = 0.0f;
        FINDER_LOGD(FINDER_TAG_UI, "double tap zoom %.2f", (double)g_zoom);
    }
}

static void build_settings_modal(lv_obj_t *scr)
{
    const theme_palette_t *p = pal();
    g_modal = lv_obj_create(scr);
    lv_obj_remove_style_all(g_modal);
    lv_obj_set_pos(g_modal, 0, 0);
    lv_obj_set_size(g_modal, SCREEN_W, SCREEN_H);
    lv_obj_set_style_bg_color(g_modal, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_modal, LV_OPA_COVER, 0);
    lv_obj_remove_flag(g_modal, LV_OBJ_FLAG_SCROLLABLE);

    g_modal_panel = lv_obj_create(g_modal);
    lv_obj_remove_style_all(g_modal_panel);
    lv_obj_set_pos(g_modal_panel, 16, 12);
    lv_obj_set_size(g_modal_panel, 688, 696);
    lv_obj_set_style_bg_color(g_modal_panel, lv_color_hex(p->panel), 0);
    lv_obj_set_style_bg_opa(g_modal_panel, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(g_modal_panel, 2, 0);
    lv_obj_set_style_border_color(g_modal_panel, lv_color_hex(p->border), 0);
    lv_obj_set_style_radius(g_modal_panel, 14, 0);
    lv_obj_remove_flag(g_modal_panel, LV_OBJ_FLAG_SCROLLABLE);

    lv_obj_t *title = make_label(g_modal_panel, "Settings", 20, 12, LBL_ACCENT);
    lv_obj_set_style_text_font(title, &lv_font_montserrat_20, 0);
    /* SIM builds crop the Settings page to y 84..720 (below the unified
     * 180x80 STOP block, screen x=[510,690), y=[2,82)), so every Settings
     * control, including Close, sits below the STOP rectangle.  The default
     * build keeps its original panel/Close geometry. */
    lv_obj_t *close = make_button(g_modal_panel, "Close", 350, 8, 116, 44, modal_close_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(close, 0), &lv_font_montserrat_16, 0);

    lv_obj_t *theme_title = make_label(g_modal_panel, "Theme", 20, 60, LBL_DIM);
    (void)theme_title;
    for (int i = 0; i <= FINDER_PREFS_THEME_MAX; i++) {
        g_theme_btns[i] = make_button(g_modal_panel, k_theme_labels[i], 20 + i * 164, 80, 156, 48,
                                      theme_btn_cb);
        lv_obj_set_user_data(g_theme_btns[i], (void *)(intptr_t)i);
        lv_obj_set_style_text_font(lv_obj_get_child(g_theme_btns[i], 0), &lv_font_montserrat_16, 0);
    }

    lv_obj_t *bright_title = make_label(g_modal_panel, "Brightness", 20, 136, LBL_DIM);
    (void)bright_title;
    g_bright_value_label = make_label(g_modal_panel, "60%", 600, 136, LBL_TEXT);
    g_bright_minus_btn = make_button(g_modal_panel, "-", 20, 160, 60, 50, bright_adjust_cb);
    lv_obj_set_user_data(g_bright_minus_btn, (void *)(intptr_t)(-FINDER_BRIGHTNESS_STEP));
    g_bright_slider = lv_slider_create(g_modal_panel);
    lv_obj_set_pos(g_bright_slider, 96, 176);
    lv_obj_set_size(g_bright_slider, 430, 22);
    lv_slider_set_range(g_bright_slider, FINDER_BRIGHTNESS_MIN, FINDER_BRIGHTNESS_MAX);
    lv_obj_set_style_bg_color(g_bright_slider, lv_color_hex(p->slider_track), LV_PART_MAIN);
    lv_obj_set_style_bg_opa(g_bright_slider, LV_OPA_COVER, LV_PART_MAIN);
    lv_obj_set_style_bg_color(g_bright_slider, lv_color_hex(p->accent), LV_PART_INDICATOR);
    lv_obj_set_style_bg_color(g_bright_slider, lv_color_hex(p->slider_knob), LV_PART_KNOB);
    lv_obj_set_style_width(g_bright_slider, 36, LV_PART_KNOB);
    lv_obj_set_style_height(g_bright_slider, 36, LV_PART_KNOB);
    lv_obj_set_style_border_width(g_bright_slider, 0, LV_PART_KNOB);
    lv_obj_set_style_shadow_width(g_bright_slider, 0, LV_PART_KNOB);
    lv_obj_set_style_shadow_width(g_bright_slider, 0, LV_PART_MAIN);
    lv_obj_set_style_border_width(g_bright_slider, 0, LV_PART_MAIN);
    lv_obj_set_style_border_width(g_bright_slider, 0, LV_PART_INDICATOR);
    lv_obj_add_event_cb(g_bright_slider, bright_slider_cb, LV_EVENT_VALUE_CHANGED, NULL);
    g_bright_plus_btn = make_button(g_modal_panel, "+", 542, 160, 60, 50, bright_adjust_cb);
    lv_obj_set_user_data(g_bright_plus_btn, (void *)(intptr_t)FINDER_BRIGHTNESS_STEP);

    lv_obj_t *to_title = make_label(g_modal_panel, "Screen timeout", 20, 218, LBL_DIM);
    (void)to_title;
    for (int i = 0; i < FINDER_AUTOOFF_OPTION_COUNT; i++) {
        g_autooff_btns[i] = make_button(g_modal_panel, k_autooff_labels[i], 20 + i * 164, 238, 156, 48,
                                        autooff_btn_cb);
        lv_obj_set_user_data(g_autooff_btns[i], (void *)(intptr_t)i);
        lv_obj_set_style_text_font(lv_obj_get_child(g_autooff_btns[i], 0), &lv_font_montserrat_16, 0);
    }

    lv_obj_t *ov_title = make_label(g_modal_panel, "Overlay", 20, 294, LBL_DIM);
    (void)ov_title;
    lv_obj_t *ov_open = make_button(g_modal_panel, "Overlay settings...", 20, 314, 230, 46,
                                    overlay_page_open_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(ov_open, 0), &lv_font_montserrat_16, 0);
    g_overlay_summary = make_label(g_modal_panel, "Normal (max 8) | mag <= 9.0", 264, 328, LBL_TEXT);
    lv_obj_set_style_text_font(g_overlay_summary, &lv_font_montserrat_16, 0);

    lv_obj_t *align_open = make_button(g_modal_panel, "Optical Alignment...", 20, 376, 230, 46,
                                       alignment_page_open_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(align_open, 0), &lv_font_montserrat_16, 0);

    lv_obj_t *view_open = make_button(g_modal_panel, "Image Orientation...", 264, 376, 232, 46,
                                      view_page_open_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(view_open, 0), &lv_font_montserrat_16, 0);

    lv_obj_t *reset = make_button(g_modal_panel, "Reset view", 510, 376, 158, 46, reset_view_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(reset, 0), &lv_font_montserrat_16, 0);

    /* Phase 11: host diagnostics and device health (read-only page, no new
     * permanent Dock button). */
    lv_obj_t *sys_open = make_button(g_modal_panel, "System Status...", 20, 428, 230, 46,
                                     sys_page_open_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(sys_open, 0), &lv_font_montserrat_16, 0);
    /* Phase 12B: Settings -> Camera (current camera, status, Change Camera,
     * Refresh List).  No new permanent Dock button. */
    lv_obj_t *cam_open = make_button(g_modal_panel, "Camera...", 264, 428, 230, 46,
                                     camera_page_open_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(cam_open, 0), &lv_font_montserrat_16, 0);

    lv_obj_t *ret_info = make_label(g_modal_panel,
        "Reticle: short-press RETICLE on preview to cycle Off / Crosshair / Telrad / Precision.",
        20, 482, LBL_DIM);
    lv_obj_set_width(ret_info, 648);
    lv_obj_set_style_text_font(ret_info, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(ret_info, LV_LABEL_LONG_MODE_WRAP);

    lv_obj_t *about_title = make_label(g_modal_panel, "About", 20, 524, LBL_DIM);
    (void)about_title;
    char about[96];
    snprintf(about, sizeof(about), "%s %s", FINDER_PRODUCT_NAME, FINDER_FIRMWARE_VERSION);
    lv_obj_t *about_line = make_label(g_modal_panel, about, 20, 546, LBL_TEXT);
    (void)about_line;
    char fwline[96];
    snprintf(fwline, sizeof(fwline), "Firmware %s", FINDER_FIRMWARE_ID);
    lv_obj_t *fw_label = make_label(g_modal_panel, fwline, 20, 568, LBL_DIM);
    (void)fw_label;
    g_about_preview_label = make_label(g_modal_panel, "Preview: --", 20, 592, LBL_TEXT);
    lv_obj_set_style_text_font(g_about_preview_label, &lv_font_montserrat_14, 0);
    g_about_solve_label = make_label(g_modal_panel, "Solve: --", 20, 614, LBL_DIM);
    lv_obj_set_style_text_font(g_about_solve_label, &lv_font_montserrat_14, 0);
    lv_obj_set_width(g_about_solve_label, 648);
    lv_label_set_long_mode(g_about_solve_label, LV_LABEL_LONG_MODE_WRAP);

    lv_obj_add_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
}

static void build_overlay_modal(lv_obj_t *scr)
{
    const theme_palette_t *p = pal();
    g_overlay_modal = lv_obj_create(scr);
    lv_obj_remove_style_all(g_overlay_modal);
    lv_obj_set_pos(g_overlay_modal, 0, 0);
    lv_obj_set_size(g_overlay_modal, SCREEN_W, SCREEN_H);
    lv_obj_set_style_bg_color(g_overlay_modal, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_overlay_modal, LV_OPA_COVER, 0);
    lv_obj_remove_flag(g_overlay_modal, LV_OBJ_FLAG_SCROLLABLE);

    g_overlay_panel = lv_obj_create(g_overlay_modal);
    lv_obj_remove_style_all(g_overlay_panel);
    lv_obj_set_pos(g_overlay_panel, 16, 120);
    lv_obj_set_size(g_overlay_panel, 688, 420);
    lv_obj_set_style_bg_color(g_overlay_panel, lv_color_hex(p->panel), 0);
    lv_obj_set_style_bg_opa(g_overlay_panel, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(g_overlay_panel, 2, 0);
    lv_obj_set_style_border_color(g_overlay_panel, lv_color_hex(p->border), 0);
    lv_obj_set_style_radius(g_overlay_panel, 14, 0);
    lv_obj_remove_flag(g_overlay_panel, LV_OBJ_FLAG_SCROLLABLE);

    lv_obj_t *title = make_label(g_overlay_panel, "Overlay settings", 20, 14, LBL_ACCENT);
    lv_obj_set_style_text_font(title, &lv_font_montserrat_20, 0);
#if FINDER_SIM_STOP_ENABLED
    /* SIM only: the overlay page Back button leaves the STOP rectangle and
     * sits below the title row (screen y 120+76=196..240); default build
     * keeps its original top-right position. */
    lv_obj_t *back = make_button(g_overlay_panel, "Back", 552, 76, 116, 44, overlay_page_back_cb);
#else
    lv_obj_t *back = make_button(g_overlay_panel, "Back", 552, 10, 116, 44, overlay_page_back_cb);
#endif
    lv_obj_set_style_text_font(lv_obj_get_child(back, 0), &lv_font_montserrat_16, 0);

    lv_obj_t *den_title = make_label(g_overlay_panel, "Density", 20, 74, LBL_DIM);
    (void)den_title;
    static const char *const density_labels[3] = {"Minimal", "Normal", "Explore"};
    for (int i = 0; i <= FINDER_PREFS_DENSITY_MAX; i++) {
        g_overlay_density_btns[i] = make_button(g_overlay_panel, density_labels[i],
                                                20 + i * 156, 98, 146, 52,
                                                overlay_density_cb);
        lv_obj_set_user_data(g_overlay_density_btns[i], (void *)(intptr_t)i);
        lv_obj_set_style_text_font(lv_obj_get_child(g_overlay_density_btns[i], 0),
                                   &lv_font_montserrat_16, 0);
    }
    lv_obj_t *den_hint = make_label(g_overlay_panel,
                                    "Minimal 3 / Normal 8 / Explore 32 targets. Off-screen targets are dropped first; labels avoid target centres and each other.",
                                    20, 164, LBL_DIM);
    lv_obj_set_width(den_hint, 648);
    lv_obj_set_style_text_font(den_hint, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(den_hint, LV_LABEL_LONG_MODE_WRAP);

    lv_obj_t *mag_title = make_label(g_overlay_panel, "Magnitude limit", 20, 244, LBL_DIM);
    (void)mag_title;
    lv_obj_t *mag_minus = make_button(g_overlay_panel, "-", 20, 270, 64, 54, mag_down_cb);
    (void)mag_minus;
    g_mag_label = make_label(g_overlay_panel, "mag 9.0", 100, 286, LBL_TEXT);
    lv_obj_set_style_text_font(g_mag_label, &lv_font_montserrat_16, 0);
    lv_obj_t *mag_plus = make_button(g_overlay_panel, "+", 220, 270, 64, 54, mag_up_cb);
    (void)mag_plus;
    lv_obj_t *mag_hint = make_label(g_overlay_panel, "Filters targets within catalog data.", 310, 286, LBL_DIM);
    lv_obj_set_style_text_font(mag_hint, &lv_font_montserrat_14, 0);

    lv_obj_t *note = make_label(g_overlay_panel,
                                "Priority: near optical axis, Messier, other deep-sky, bright stars. Labels depend on current zoom and pan.",
                                20, 344, LBL_DIM);
    lv_obj_set_width(note, 648);
    lv_obj_set_style_text_font(note, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(note, LV_LABEL_LONG_MODE_WRAP);

    lv_obj_add_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
}

static void build_param_modal(lv_obj_t *scr)
{
    const theme_palette_t *p = pal();
    g_param_modal = lv_obj_create(scr);
    lv_obj_remove_style_all(g_param_modal);
    lv_obj_set_pos(g_param_modal, 0, 0);
    lv_obj_set_size(g_param_modal, SCREEN_W, SCREEN_H);
    lv_obj_set_style_bg_color(g_param_modal, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_param_modal, LV_OPA_COVER, 0);
    lv_obj_remove_flag(g_param_modal, LV_OBJ_FLAG_SCROLLABLE);

    g_param_panel = lv_obj_create(g_param_modal);
    lv_obj_remove_style_all(g_param_panel);
    lv_obj_set_pos(g_param_panel, 20, 140);
    lv_obj_set_size(g_param_panel, 680, 400);
    lv_obj_set_style_bg_color(g_param_panel, lv_color_hex(p->panel), 0);
    lv_obj_set_style_bg_opa(g_param_panel, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(g_param_panel, 2, 0);
    lv_obj_set_style_border_color(g_param_panel, lv_color_hex(p->border), 0);
    lv_obj_set_style_radius(g_param_panel, 14, 0);
    lv_obj_remove_flag(g_param_panel, LV_OBJ_FLAG_SCROLLABLE);

    g_param_title = make_label(g_param_panel, "Exposure", 20, 14, LBL_ACCENT);
    lv_obj_set_style_text_font(g_param_title, &lv_font_montserrat_20, 0);
#if FINDER_SIM_STOP_ENABLED
    /* SIM only: EXP/GAIN page keeps its title row at its original place and
     * shifts the isolated Close below the STOP block (y 2..82 screen), so
     * no control sits inside the STOP rectangle. */
    lv_obj_t *close = make_button(g_param_panel, "Close", 540, 122, 120, 46, param_close_cb);
#else
    lv_obj_t *close = make_button(g_param_panel, "Close", 540, 10, 120, 46, param_close_cb);
#endif
    lv_obj_set_style_text_font(lv_obj_get_child(close, 0), &lv_font_montserrat_16, 0);
    g_param_current = make_label(g_param_panel, "Current: --", 20, 62, LBL_TEXT);
    lv_obj_set_style_text_font(g_param_current, &lv_font_montserrat_16, 0);

    for (int i = 0; i < MAX_PRESETS; i++) {
        int col = i % 5;
        int row = i / 5;
        g_exp_btns[i] = make_button(g_param_panel, "-", 24 + col * 128, 126 + row * 84, 120, 68,
                                    exp_click_cb);
        lv_obj_set_user_data(g_exp_btns[i], (void *)(intptr_t)i);
        g_exp_labels[i] = lv_obj_get_child(g_exp_btns[i], 0);
        lv_obj_set_style_text_font(g_exp_labels[i], &lv_font_montserrat_16, 0);
        lv_obj_add_flag(g_exp_btns[i], LV_OBJ_FLAG_HIDDEN);
    }
    for (int i = 0; i < MAX_GAIN_PRESETS; i++) {
        int col = i % 5;
        int row = i / 5;
        g_gain_btns[i] = make_button(g_param_panel, "-", 24 + col * 128, 126 + row * 84,
                                     120, 68, gain_click_cb);
        lv_obj_set_user_data(g_gain_btns[i], (void *)(intptr_t)i);
        g_gain_labels[i] = lv_obj_get_child(g_gain_btns[i], 0);
        lv_obj_set_style_text_font(g_gain_labels[i], &lv_font_montserrat_16, 0);
        lv_obj_add_flag(g_gain_btns[i], LV_OBJ_FLAG_HIDDEN);
    }

    lv_obj_add_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);
}

/* ---------- Phase 06: alignment page + calibration mode (UI thread) ---------- */

static bool build_finder_view_from_snap(const app_state_t *snap, finder_view_t *view,
                                        finder_transform_t *tr)
{
    memset(view, 0, sizeof(*view));
    memset(tr, 0, sizeof(*tr));
    if (snap == NULL || snap->img_w <= 0 || snap->img_h <= 0) {
        return false;
    }
    float fw = 0.0f, fh = 0.0f;
    if (g_calibrating && g_cal_frame_w > 0.0f && g_cal_frame_h > 0.0f) {
        fw = g_cal_frame_w;
        fh = g_cal_frame_h;
    } else if (snap->cam_w > 0 && snap->cam_h > 0) {
        fw = (float)snap->cam_w;
        fh = (float)snap->cam_h;
    } else if (snap->optics.have_current_geometry &&
               snap->optics.current_w > 0 && snap->optics.current_h > 0) {
        fw = (float)snap->optics.current_w;
        fh = (float)snap->optics.current_h;
    } else {
        fw = (float)snap->img_w;
        fh = (float)snap->img_h;
    }
    view->frame_w = fw;
    view->frame_h = fh;
    view->img_w = (float)snap->img_w;
    view->img_h = (float)snap->img_h;
    /* Phase 15R4A-4: the viewport is the effective preview rectangle the
     * layout placed (status strip / dock row excluded; SIM page y 84..),
     * never a second parallel origin. */
#if FINDER_SIM_STOP_ENABLED
    float vx0 = 0.0f, vy0 = 0.0f, vx1 = (float)SCREEN_W, vy1 = (float)SCREEN_H;
    {
        int ix0 = 0, iy0 = 0, ix1 = 0, iy1 = 0;
        if (preview_viewport_now(&ix0, &iy0, &ix1, &iy1)) {
            vx0 = (float)ix0;
            vy0 = (float)iy0;
            vx1 = (float)ix1;
            vy1 = (float)iy1;
        } else {
            /* layout not applied yet: the mode defines the same rectangle. */
            vy0 = (float)(g_immersive ? FINDER_STOP_SHIFT_Y : FINDER_STOP_SHIFT_Y + STATUS_H);
            vy1 = (float)(g_immersive ? SCREEN_H : DOCK_Y);
        }
    }
    view->view_x = vx0;
    view->view_y = vy0;
    view->view_w = vx1 - vx0;
    view->view_h = vy1 - vy0;
#else
    view->view_x = 0.0f;
    view->view_y = (float)(g_immersive ? 0 : STATUS_H);
    view->view_w = (float)SCREEN_W;
    view->view_h = (float)(g_immersive ? SCREEN_H : DOCK_Y) - view->view_y;
#endif
    view->zoom = g_zoom;
    view->pan_x = g_pan_x;
    view->pan_y = g_pan_y;
    view->optical_axis_set = snap->optics.active_point_valid;
    view->optical_axis_x = snap->optics.active_x;
    view->optical_axis_y = snap->optics.active_y;
    view->orientation_rotation = snap->img_rot <= 3u ? snap->img_rot : 0u;
    view->orientation_flip_h = snap->img_flip_h;
    view->orientation_flip_v = snap->img_flip_v;
    finder_coords_clamp_pan(view, &g_pan_x, &g_pan_y);
    view->pan_x = g_pan_x;
    view->pan_y = g_pan_y;
    finder_coords_compute(view, tr);
    return tr->valid;
}

static void calibration_set_dock(bool calibrating)
{
    lv_obj_t *objs[4] = {g_solve_btn, g_overlay_btn, g_settings_btn, g_message_label};
    for (int i = 0; i < 4; i++) {
        if (objs[i] == NULL) {
            continue;
        }
        if (calibrating) {
            lv_obj_add_flag(objs[i], LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_remove_flag(objs[i], LV_OBJ_FLAG_HIDDEN);
        }
    }
    if (g_cal_panel != NULL) {
        if (calibrating) {
            lv_obj_remove_flag(g_cal_panel, LV_OBJ_FLAG_HIDDEN);
            lv_obj_move_foreground(g_cal_panel);
        } else {
            lv_obj_add_flag(g_cal_panel, LV_OBJ_FLAG_HIDDEN);
        }
    }
    if (g_zoom_in_btn != NULL) {
        if (calibrating || !g_immersive) {
            lv_obj_remove_flag(g_zoom_in_btn, LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_add_flag(g_zoom_in_btn, LV_OBJ_FLAG_HIDDEN);
        }
    }
    if (g_zoom_out_btn != NULL) {
        if (calibrating || !g_immersive) {
            lv_obj_remove_flag(g_zoom_out_btn, LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_add_flag(g_zoom_out_btn, LV_OBJ_FLAG_HIDDEN);
        }
    }
    if (g_reticle_btn != NULL) {
        if (calibrating || g_immersive) {
            lv_obj_add_flag(g_reticle_btn, LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_remove_flag(g_reticle_btn, LV_OBJ_FLAG_HIDDEN);
        }
    }
}

static bool calibration_enter(void)
{
    if (g_calibrating) {
        return true;
    }
    static optics_status_t st;
    static optics_profile_t prof;
    memset(&st, 0, sizeof(st));
    memset(&prof, 0, sizeof(prof));
    if (!optics_copy_active(&st, &prof) || prof.id[0] == '\0') {
        snprintf(g_align_message, sizeof(g_align_message),
                 "No active optics profile loaded");
        refresh_alignment_ui();
        return false;
    }
    if (!st.parsed || st.error[0] != '\0' || !st.have_current_geometry ||
        st.current_w <= 0 || st.current_h <= 0 || st.geometry_key[0] == '\0') {
        snprintf(g_align_message, sizeof(g_align_message),
                 "Camera geometry unavailable: start live preview in SharpCap");
        refresh_alignment_ui();
        return false;
    }
    g_cal_saved_zoom = g_zoom;
    g_cal_saved_pan_x = g_pan_x;
    g_cal_saved_pan_y = g_pan_y;
    snprintf(g_cal_profile_id, sizeof(g_cal_profile_id), "%s", prof.id);
    snprintf(g_cal_profile_name, sizeof(g_cal_profile_name), "%s", prof.name);
    snprintf(g_cal_geometry_key, sizeof(g_cal_geometry_key), "%s", st.geometry_key);
    g_cal_frame_w = (float)st.current_w;
    g_cal_frame_h = (float)st.current_h;
    if (strcmp(prof.state, "calibrated") == 0 && prof.active_point_valid) {
        g_cal_x = prof.active_x;
        g_cal_y = prof.active_y;
    } else {
        finder_cal_center(g_cal_frame_w, g_cal_frame_h, &g_cal_x, &g_cal_y);
    }
    finder_cal_clamp_point(g_cal_frame_w, g_cal_frame_h, g_cal_x, g_cal_y,
                           &g_cal_x, &g_cal_y);
    g_cal_saving = false;
    g_cal_geom_changed = false;
    snprintf(g_cal_message, sizeof(g_cal_message), "Tap star on preview to select");
    g_align_reset_armed = false;
    if (g_modal != NULL) lv_obj_add_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_overlay_modal != NULL) lv_obj_add_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_param_modal != NULL) lv_obj_add_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_alignment_modal != NULL) lv_obj_add_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_view_modal != NULL) lv_obj_add_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN);
    target_modal_hide_only();
    g_params_open = false;
    g_param_kind = 0;
    g_calibrating = true;
    g_preview_pause = false;
    g_modal_open = false;
    apply_zoom(1.0f);
    g_pan_x = 0.0f;
    g_pan_y = 0.0f;
    finder_tap_reset(&g_tap);
    calibration_set_dock(true);
    state_set_message("Calibration mode: tap star, zoom, fine-tune, Save");
    g_last_activity_tick = lv_tick_get();
    ESP_LOGI(FINDER_TAG_UI, "calibration enter profile %s frame %dx%d",
                g_cal_profile_id, (int)g_cal_frame_w, (int)g_cal_frame_h);
    return true;
}

static void calibration_exit(bool restore_view)
{
    if (!g_calibrating) {
        return;
    }
    g_calibrating = false;
    g_cal_saving = false;
    g_cal_geom_changed = false;
    g_cal_message[0] = '\0';
    g_align_reset_armed = false;
    calibration_set_dock(false);
    if (restore_view) {
        apply_zoom(g_cal_saved_zoom);
        g_pan_x = g_cal_saved_pan_x;
        g_pan_y = g_cal_saved_pan_y;
    }
    finder_tap_reset(&g_tap);
    g_modal_open = modal_any_open();
    g_preview_pause = g_params_open || (g_modal != NULL &&
                      !lv_obj_has_flag(g_modal, LV_OBJ_FLAG_HIDDEN)) ||
                      (g_alignment_modal != NULL &&
                       !lv_obj_has_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN)) ||
                      (g_view_modal != NULL &&
                       !lv_obj_has_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN)) ||
                      (g_overlay_modal != NULL &&
                       !lv_obj_has_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN)) ||
                      (g_target_modal != NULL &&
                       !lv_obj_has_flag(g_target_modal, LV_OBJ_FLAG_HIDDEN)) ||
                      solve_assist_modal_visible();
    g_last_activity_tick = lv_tick_get();
    ESP_LOGI(FINDER_TAG_UI, "calibration exit");
}

static bool calibration_pick_screen(int screen_x, int screen_y)
{
    if (!g_calibrating || g_cal_saving || g_cal_geom_changed) {
        return false;
    }
    /* Phase 15R4A-4: a calibration point is a point on the live preview.  The
     * status strip / dock row (normal) or the region outside the preview,
     * the STOP block, the shown Sync entry, the lock chip and the shown
     * zoom / RETICLE controls never place a calibration point. */
    if (g_modal_open || !g_screen_on || g_wake_swallow ||
        !preview_point_allowed(screen_x, screen_y)) {
        /* The candidate point is unchanged; say why the contact was ignored. */
        snprintf(g_cal_message, sizeof(g_cal_message),
                 "Tap inside the camera image (not black bars)");
        return false;
    }
    static app_state_t snap;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    snap = s_state;
    xSemaphoreGive(s_state_lock);
    finder_view_t view;
    finder_transform_t tr;
    if (!build_finder_view_from_snap(&snap, &view, &tr)) {
        snprintf(g_cal_message, sizeof(g_cal_message), "Preview unavailable");
        return false;
    }
    float fx = 0.0f, fy = 0.0f;
    if (!finder_cal_select_screen(&view, &tr, (float)screen_x, (float)screen_y,
                                  &fx, &fy)) {
        snprintf(g_cal_message, sizeof(g_cal_message),
                 "Tap inside the camera image (not black bars)");
        return false;
    }
    if (!finder_cal_clamp_point(g_cal_frame_w, g_cal_frame_h, fx, fy, &fx, &fy)) {
        return false;
    }
    g_cal_x = fx;
    g_cal_y = fy;
    g_cal_message[0] = '\0';
    FINDER_LOGD(FINDER_TAG_UI, "calibration pick %.2f,%.2f", (double)g_cal_x,
                (double)g_cal_y);
    return true;
}

static void calibration_fine_cb(lv_event_t *e)
{
    if (!g_calibrating || g_cal_saving || g_cal_geom_changed) {
        return;
    }
    int dir = (int)(intptr_t)lv_obj_get_user_data(lv_event_get_target(e));
    float dx = 0.0f, dy = 0.0f;
    const float step = FINDER_CAL_FINE_STEP_FRAME;
    if (dir == 0) dx = -step;
    else if (dir == 1) dy = -step;
    else if (dir == 2) dy = step;
    else if (dir == 3) dx = step;
    float nx = g_cal_x, ny = g_cal_y;
    if (finder_cal_fine_tune(g_cal_frame_w, g_cal_frame_h, g_cal_x, g_cal_y,
                             dx, dy, &nx, &ny)) {
        g_cal_x = nx;
        g_cal_y = ny;
        g_cal_message[0] = '\0';
    }
    g_last_activity_tick = lv_tick_get();
}

static void calibration_center_cb(lv_event_t *e)
{
    (void)e;
    if (!g_calibrating || g_cal_saving || g_cal_geom_changed) {
        return;
    }
    if (finder_cal_center(g_cal_frame_w, g_cal_frame_h, &g_cal_x, &g_cal_y)) {
        snprintf(g_cal_message, sizeof(g_cal_message),
                 "Candidate reset to image center (not saved)");
    }
    g_last_activity_tick = lv_tick_get();
}

static void calibration_cancel_cb(lv_event_t *e)
{
    (void)e;
    if (!g_calibrating || g_cal_saving) {
        return;
    }
    calibration_exit(true);
    state_set_message("Calibration canceled: nothing saved");
    ESP_LOGI(FINDER_TAG_UI, "calibration cancel (no save)");
}

static void calibration_save_cb(lv_event_t *e)
{
    (void)e;
    if (!g_calibrating || g_cal_saving) {
        return;
    }
    if (g_cal_geom_changed) {
        snprintf(g_cal_message, sizeof(g_cal_message),
                 "Geometry changed: Cancel, reopen alignment, recalibrate");
        return;
    }
    if (optics_busy()) {
        snprintf(g_cal_message, sizeof(g_cal_message), "Busy: try again");
        return;
    }
    static optics_status_t st;
    memset(&st, 0, sizeof(st));
    if (!optics_copy_active(&st, NULL) || !st.have_current_geometry ||
        strcmp(st.geometry_key, g_cal_geometry_key) != 0) {
        g_cal_geom_changed = true;
        snprintf(g_cal_message, sizeof(g_cal_message),
                 "Geometry changed: Cancel, reopen alignment, recalibrate");
        return;
    }
    if (optics_submit_request(OPTICS_OP_SAVE, g_cal_profile_id, g_cal_x, g_cal_y,
                              g_cal_geometry_key)) {
        g_cal_saving = true;
        snprintf(g_cal_message, sizeof(g_cal_message), "Saving alignment...");
    } else {
        snprintf(g_cal_message, sizeof(g_cal_message), "Busy: try again");
    }
    g_last_activity_tick = lv_tick_get();
}

static void alignment_page_open_cb(lv_event_t *e)
{
    (void)e;
    if (g_calibrating) {
        return;
    }
    g_params_open = false;
    g_param_kind = 0;
    if (g_param_modal != NULL) lv_obj_add_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_modal != NULL) lv_obj_add_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_overlay_modal != NULL) lv_obj_add_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_view_modal != NULL) lv_obj_add_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN);
    target_modal_hide_only();
    g_align_reset_armed = false;
    g_align_message[0] = '\0';
    g_preview_pause = true;
    g_modal_open = true;
    finder_tap_reset(&g_tap);
    refresh_modal_ui();
    refresh_alignment_ui();
    if (g_alignment_modal != NULL) {
        lv_obj_remove_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_alignment_modal);
    }
    send_ui_cmd(CMD_OPTICS_REFRESH, 0);
    g_last_activity_tick = lv_tick_get();
}

static void alignment_back_cb(lv_event_t *e)
{
    (void)e;
    if (g_alignment_modal != NULL) {
        lv_obj_add_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN);
    }
    g_align_reset_armed = false;
    g_preview_pause = true;
    g_modal_open = true;
    finder_tap_reset(&g_tap);
    refresh_modal_ui();
    refresh_alignment_ui();
    if (g_modal != NULL) {
        lv_obj_remove_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_modal);
    }
    g_last_activity_tick = lv_tick_get();
}

static void alignment_step_profile(int delta)
{
    if (g_calibrating || optics_busy()) {
        return;
    }
    static optics_status_t st;
    memset(&st, 0, sizeof(st));
    optics_copy_active(&st, NULL);
    if (!st.parsed || st.count < 2) {
        return;
    }
    char next_id[FINDER_OPTICS_ID_MAX] = "";
    char next_name[FINDER_OPTICS_NAME_MAX] = "";
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    int count = s_state.optics.count;
    int active = s_state.optics.active_index;
    if (count > 0 && count <= FINDER_OPTICS_MAX_PROFILES) {
        int idx = active < 0 ? 0 : (active + delta + count * 4) % count;
        snprintf(next_id, sizeof(next_id), "%s", s_optics_profiles[idx].id);
        snprintf(next_name, sizeof(next_name), "%s", s_optics_profiles[idx].name);
    }
    xSemaphoreGive(s_state_lock);
    if (next_id[0] == '\0') {
        return;
    }
    g_align_reset_armed = false;
    if (optics_submit_request(OPTICS_OP_SELECT, next_id, 0.0f, 0.0f, NULL)) {
        snprintf(g_align_message, sizeof(g_align_message), "Switching to %s...",
                 next_name);
    } else {
        snprintf(g_align_message, sizeof(g_align_message), "Busy: try again");
    }
    refresh_alignment_ui();
    g_last_activity_tick = lv_tick_get();
}

static void alignment_prev_cb(lv_event_t *e)
{
    (void)e;
    alignment_step_profile(-1);
}

static void alignment_next_cb(lv_event_t *e)
{
    (void)e;
    alignment_step_profile(1);
}

static void alignment_calibrate_cb(lv_event_t *e)
{
    (void)e;
    if (g_calibrating || optics_busy()) {
        return;
    }
    g_align_message[0] = '\0';
    if (!calibration_enter()) {
        refresh_alignment_ui();
    }
    g_last_activity_tick = lv_tick_get();
}

static void alignment_reset_cb(lv_event_t *e)
{
    (void)e;
    if (optics_busy()) {
        return;
    }
    static optics_status_t st;
    static optics_profile_t prof;
    memset(&st, 0, sizeof(st));
    memset(&prof, 0, sizeof(prof));
    if (!optics_copy_active(&st, &prof) || !prof.calibrated) {
        g_align_reset_armed = false;
        snprintf(g_align_message, sizeof(g_align_message),
                 "No stored calibration to reset");
        refresh_alignment_ui();
        return;
    }
    uint32_t now = lv_tick_get();
    if (!g_align_reset_armed || (now - g_align_reset_arm_tick) > 4000u) {
        g_align_reset_armed = true;
        g_align_reset_arm_tick = now;
        snprintf(g_align_message, sizeof(g_align_message),
                 "Tap Reset alignment again to confirm");
        refresh_alignment_ui();
        g_last_activity_tick = now;
        return;
    }
    g_align_reset_armed = false;
    if (optics_submit_request(OPTICS_OP_RESET, prof.id, 0.0f, 0.0f, NULL)) {
        snprintf(g_align_message, sizeof(g_align_message), "Resetting alignment...");
    } else {
        snprintf(g_align_message, sizeof(g_align_message), "Busy: try again");
    }
    refresh_alignment_ui();
    g_last_activity_tick = now;
}

static void build_alignment_modal(lv_obj_t *scr)
{
    const theme_palette_t *p = pal();
    g_alignment_modal = lv_obj_create(scr);
    lv_obj_remove_style_all(g_alignment_modal);
    lv_obj_set_pos(g_alignment_modal, 0, 0);
    lv_obj_set_size(g_alignment_modal, SCREEN_W, SCREEN_H);
    lv_obj_set_style_bg_color(g_alignment_modal, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_alignment_modal, LV_OPA_COVER, 0);
    lv_obj_remove_flag(g_alignment_modal, LV_OBJ_FLAG_SCROLLABLE);

    g_alignment_panel = lv_obj_create(g_alignment_modal);
    lv_obj_remove_style_all(g_alignment_panel);
    lv_obj_set_pos(g_alignment_panel, 16, 12);
    lv_obj_set_size(g_alignment_panel, 688, 696);
    lv_obj_set_style_bg_color(g_alignment_panel, lv_color_hex(p->panel), 0);
    lv_obj_set_style_bg_opa(g_alignment_panel, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(g_alignment_panel, 2, 0);
    lv_obj_set_style_border_color(g_alignment_panel, lv_color_hex(p->border), 0);
    lv_obj_set_style_radius(g_alignment_panel, 14, 0);
    lv_obj_remove_flag(g_alignment_panel, LV_OBJ_FLAG_SCROLLABLE);

    lv_obj_t *title = make_label(g_alignment_panel, "Optical Alignment", 20, 14, LBL_ACCENT);
    lv_obj_set_style_text_font(title, &lv_font_montserrat_20, 0);
    lv_obj_t *back = make_button(g_alignment_panel, "Back", 350, 10, 116, 44,
                                 alignment_back_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(back, 0), &lv_font_montserrat_16, 0);

    lv_obj_t *guide = make_label(g_alignment_panel,
        "1. Center a bright star in the eyepiece.\n"
        "2. Tap the same star on the preview.\n"
        "3. Fine-tune the crosshair with arrows or zoom.\n"
        "4. Save alignment.",
        20, 64, LBL_TEXT);
    lv_obj_set_width(guide, 648);
    lv_obj_set_style_text_font(guide, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(guide, LV_LABEL_LONG_MODE_WRAP);

    g_align_prev_btn = make_button(g_alignment_panel, "<", 20, 146, 56, 44,
                                   alignment_prev_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_align_prev_btn, 0),
                               &lv_font_montserrat_20, 0);
    g_align_profile_label = make_label(g_alignment_panel, "Profile --", 88, 158, LBL_ACCENT);
    lv_obj_set_pos(g_align_profile_label, 88, 158);
    lv_obj_set_width(g_align_profile_label, 450);
    lv_obj_set_style_text_font(g_align_profile_label, &lv_font_montserrat_16, 0);
    lv_label_set_long_mode(g_align_profile_label, LV_LABEL_LONG_MODE_DOTS);
    g_align_next_btn = make_button(g_alignment_panel, ">", 552, 146, 56, 44,
                                   alignment_next_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_align_next_btn, 0),
                               &lv_font_montserrat_20, 0);

    g_align_status_label = make_label(g_alignment_panel, "Status: --", 20, 200, LBL_TEXT);
    lv_obj_set_width(g_align_status_label, 648);
    lv_obj_set_style_text_font(g_align_status_label, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_align_status_label, LV_LABEL_LONG_MODE_WRAP);

    g_align_detail_label = make_label(g_alignment_panel, "Details: --", 20, 292, LBL_DIM);
    lv_obj_set_width(g_align_detail_label, 648);
    lv_obj_set_style_text_font(g_align_detail_label, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_align_detail_label, LV_LABEL_LONG_MODE_WRAP);

    g_align_calibrate_btn = make_button(g_alignment_panel, "Calibrate", 20, 398, 300, 54,
                                        alignment_calibrate_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_align_calibrate_btn, 0),
                               &lv_font_montserrat_20, 0);
    g_align_reset_btn = make_button(g_alignment_panel, "Reset alignment", 330, 398, 338, 54,
                                    alignment_reset_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_align_reset_btn, 0),
                               &lv_font_montserrat_20, 0);

    lv_obj_t *note = make_label(g_alignment_panel,
        "Calibration changes the software crosshair point stored in camera frame "
        "coordinates. No telescope or camera motion command is sent. Camera/eyepiece "
        "flexure, slippage or loose mounting must be fixed mechanically.",
        20, 466, LBL_DIM);
    lv_obj_set_width(note, 648);
    lv_obj_set_style_text_font(note, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(note, LV_LABEL_LONG_MODE_WRAP);

    g_align_message_label = make_label(g_alignment_panel, "", 20, 586, LBL_ACCENT);
    lv_obj_set_width(g_align_message_label, 648);
    lv_obj_set_style_text_font(g_align_message_label, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_align_message_label, LV_LABEL_LONG_MODE_WRAP);

    lv_obj_add_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN);
}

/* ---------- Phase 07R: image orientation page (UI thread) ---------- */

static void style_toggle_button(lv_obj_t *btn, bool active, bool enabled)
{
    if (btn == NULL) {
        return;
    }
    const theme_palette_t *c = pal();
    if (enabled) {
        lv_obj_remove_state(btn, LV_STATE_DISABLED);
    } else {
        lv_obj_add_state(btn, LV_STATE_DISABLED);
    }
    lv_obj_set_style_bg_color(btn, lv_color_hex(active ? c->btn_active : c->btn), 0);
    lv_obj_t *label = lv_obj_get_child(btn, 0);
    if (label != NULL) {
        lv_obj_set_style_text_color(label, lv_color_hex(enabled ? c->text : c->dim), 0);
    }
}

static void orientation_changed_refresh(void)
{
    s_preview_force_gen++;
    refresh_view_modal_ui();
    g_last_activity_tick = lv_tick_get();
}

static void rot_btn_cb(lv_event_t *e)
{
    uint8_t idx = (uint8_t)(intptr_t)lv_obj_get_user_data(lv_event_get_target(e));
    if (idx > FINDER_PREFS_ROTATION_MAX) {
        return;
    }
    finder_prefs_t p;
    finder_prefs_get(&p);
    if (p.view_rotation == idx) {
        return;
    }
    p.view_rotation = idx;
    finder_prefs_update(&p);
    FINDER_LOGD(FINDER_TAG_UI, "view rotation %u deg", (unsigned)idx * 90u);
    orientation_changed_refresh();
}

static void flip_h_cb(lv_event_t *e)
{
    (void)e;
    finder_prefs_t p;
    finder_prefs_get(&p);
    p.view_flip_h = p.view_flip_h ? 0u : 1u;
    finder_prefs_update(&p);
    FINDER_LOGD(FINDER_TAG_UI, "view flip_h %u", (unsigned)p.view_flip_h);
    orientation_changed_refresh();
}

static void flip_v_cb(lv_event_t *e)
{
    (void)e;
    finder_prefs_t p;
    finder_prefs_get(&p);
    p.view_flip_v = p.view_flip_v ? 0u : 1u;
    finder_prefs_update(&p);
    FINDER_LOGD(FINDER_TAG_UI, "view flip_v %u", (unsigned)p.view_flip_v);
    orientation_changed_refresh();
}

static void view_page_open_cb(lv_event_t *e)
{
    (void)e;
    if (g_calibrating) {
        return;
    }
    g_params_open = false;
    g_param_kind = 0;
    if (g_param_modal != NULL) lv_obj_add_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_modal != NULL) lv_obj_add_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_overlay_modal != NULL) lv_obj_add_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_alignment_modal != NULL) lv_obj_add_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN);
    target_modal_hide_only();
    g_align_reset_armed = false;
    g_preview_pause = true;
    g_modal_open = true;
    finder_tap_reset(&g_tap);
    refresh_modal_ui();
    refresh_view_modal_ui();
    if (g_view_modal != NULL) {
        lv_obj_remove_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_view_modal);
    }
    send_ui_cmd(CMD_OPTICS_REFRESH, 0);
    g_last_activity_tick = lv_tick_get();
}

static void view_page_back_cb(lv_event_t *e)
{
    (void)e;
    if (g_view_modal != NULL) {
        lv_obj_add_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN);
    }
    g_preview_pause = true;
    g_modal_open = true;
    finder_tap_reset(&g_tap);
    refresh_modal_ui();
    if (g_modal != NULL) {
        lv_obj_remove_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_modal);
    }
    g_last_activity_tick = lv_tick_get();
}

static void build_view_modal(lv_obj_t *scr)
{
    const theme_palette_t *p = pal();
    g_view_modal = lv_obj_create(scr);
    lv_obj_remove_style_all(g_view_modal);
    lv_obj_set_pos(g_view_modal, 0, 0);
    lv_obj_set_size(g_view_modal, SCREEN_W, SCREEN_H);
    lv_obj_set_style_bg_color(g_view_modal, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_view_modal, LV_OPA_COVER, 0);
    lv_obj_remove_flag(g_view_modal, LV_OBJ_FLAG_SCROLLABLE);

    g_view_panel = lv_obj_create(g_view_modal);
    lv_obj_remove_style_all(g_view_panel);
    lv_obj_set_pos(g_view_panel, 16, 12);
    lv_obj_set_size(g_view_panel, 688, 696);
    lv_obj_set_style_bg_color(g_view_panel, lv_color_hex(p->panel), 0);
    lv_obj_set_style_bg_opa(g_view_panel, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(g_view_panel, 2, 0);
    lv_obj_set_style_border_color(g_view_panel, lv_color_hex(p->border), 0);
    lv_obj_set_style_radius(g_view_panel, 14, 0);
    lv_obj_remove_flag(g_view_panel, LV_OBJ_FLAG_SCROLLABLE);

    lv_obj_t *title = make_label(g_view_panel, "Image Orientation", 20, 12, LBL_ACCENT);
    lv_obj_set_style_text_font(title, &lv_font_montserrat_20, 0);
    lv_obj_t *back = make_button(g_view_panel, "Back", 350, 8, 116, 44,
                                 view_page_back_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(back, 0), &lv_font_montserrat_16, 0);

    g_orient_info_label = make_label(g_view_panel, "Profile: --", 20, 58, LBL_TEXT);
    lv_obj_set_width(g_orient_info_label, 648);
    lv_obj_set_height(g_orient_info_label, 70);
    lv_obj_set_style_text_font(g_orient_info_label, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_orient_info_label, LV_LABEL_LONG_MODE_WRAP);

    g_orient_scale_label = make_label(g_view_panel, "Angular scale: --", 20, 132, LBL_INFO);
    lv_obj_set_width(g_orient_scale_label, 648);
    lv_obj_set_height(g_orient_scale_label, 44);
    lv_obj_set_style_text_font(g_orient_scale_label, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_orient_scale_label, LV_LABEL_LONG_MODE_WRAP);

    lv_obj_t *ori_title = make_label(g_view_panel,
        "Image orientation (display only)", 20, 190, LBL_DIM);
    (void)ori_title;
    static const char *const rot_labels[4] = {"0 deg", "90 deg", "180 deg", "270 deg"};
    for (int i = 0; i < 4; i++) {
        g_rot_btns[i] = make_button(g_view_panel, rot_labels[i], 20 + i * 164, 212,
                                    156, 46, rot_btn_cb);
        lv_obj_set_user_data(g_rot_btns[i], (void *)(intptr_t)i);
        lv_obj_set_style_text_font(lv_obj_get_child(g_rot_btns[i], 0),
                                   &lv_font_montserrat_16, 0);
    }
    g_flip_h_btn = make_button(g_view_panel, "Horizontal flip: OFF", 20, 268, 320, 46, flip_h_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_flip_h_btn, 0),
                               &lv_font_montserrat_16, 0);
    g_flip_v_btn = make_button(g_view_panel, "Vertical flip: OFF", 348, 268, 320, 46, flip_v_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_flip_v_btn, 0),
                               &lv_font_montserrat_16, 0);

    lv_obj_t *note = make_label(g_view_panel,
        "Local ESP32 display transform only; SharpCap's original image is unchanged. "
        "Orientation applies to the image, reticle, angular rings, calibration, overlay "
        "and taps. Reticle center uses the calibrated optical axis; uncalibrated profiles "
        "use the image center. Angular rings use a verified WCS pixel scale (cached after "
        "a solve expires) or an explicit estimate.",
        20, 336, LBL_DIM);
    lv_obj_set_width(note, 648);
    lv_obj_set_height(note, 130);
    lv_obj_set_style_text_font(note, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(note, LV_LABEL_LONG_MODE_WRAP);

    lv_obj_add_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN);
}

/* ---------- Phase 11: System Status page (Settings -> System Status) ---------- */

static uint8_t diag_state_role(uint8_t state)
{
    switch (state) {
    case FINDER_DIAG_ST_READY: return LBL_OK;
    case FINDER_DIAG_ST_UNAVAILABLE:
    case FINDER_DIAG_ST_ERROR: return LBL_BAD;
    case FINDER_DIAG_ST_STARTING:
    case FINDER_DIAG_ST_RECOVERING: return LBL_INFO;
    default: return LBL_DIM;
    }
}

static void sys_set_row(lv_obj_t *label, char *cache, const char *text, uint8_t role)
{
    if (label == NULL || cache == NULL || text == NULL) {
        return;
    }
    ui_set_label_cached(label, cache, FINDER_DIAG_TEXT_MAX, text);
    lv_obj_set_style_text_color(label, lv_color_hex(role_color(role)), 0);
}

static void refresh_sys_status_ui(const app_state_t *snap,
                                  const finder_diag_report_t *rep, bool paused)
{
    if (g_sys_modal == NULL || rep == NULL || snap == NULL) {
        return;
    }
    (void)paused;
    static const uint8_t conn_layers[6] = {
        FINDER_DIAG_LAYER_USB, FINDER_DIAG_LAYER_RELAY, FINDER_DIAG_LAYER_AUTH,
        FINDER_DIAG_LAYER_GATEWAY, FINDER_DIAG_LAYER_SHARPCAP, FINDER_DIAG_LAYER_ADAPTER,
    };
    static char conn_cache[7][FINDER_DIAG_TEXT_MAX];
    static char cam_cache[9][FINDER_DIAG_TEXT_MAX];
    static char dev_cache[5][FINDER_DIAG_TEXT_MAX];
    for (int i = 0; i < 6; i++) {
        uint8_t layer = conn_layers[i];
        sys_set_row(g_sys_conn_vals[i], conn_cache[i],
                    finder_diag_layer_value(rep, layer),
                    diag_state_role(rep->layers[layer].state));
    }
    /* Last error category (relay-observed host error metadata; never text). */
    if (!rep->host_fresh) {
        sys_set_row(g_sys_conn_vals[6], conn_cache[6], "Unknown", LBL_DIM);
    } else if (rep->last_error_category[0] != '\0') {
        sys_set_row(g_sys_conn_vals[6], conn_cache[6], rep->last_error_category, LBL_BAD);
    } else {
        sys_set_row(g_sys_conn_vals[6], conn_cache[6], "None", LBL_OK);
    }

    char text[96];
    uint8_t cam_role = diag_state_role(rep->layers[FINDER_DIAG_LAYER_CAMERA].state);
    if (snap->camera_actual_known && snap->camera_actual_name[0] != '\0') {
        snprintf(text, sizeof(text), "%.72s (%s)", snap->camera_actual_name,
                 finder_diag_layer_value(rep, FINDER_DIAG_LAYER_CAMERA));
        sys_set_row(g_sys_cam_vals[0], cam_cache[0], text, cam_role);
    } else {
        sys_set_row(g_sys_cam_vals[0], cam_cache[0],
                    finder_diag_layer_value(rep, FINDER_DIAG_LAYER_CAMERA), cam_role);
    }
    finder_mount_state_t mount_state = (finder_mount_state_t)snap->mount_state;
    uint8_t mount_role = LBL_DIM;
    if (mount_state == FINDER_MOUNT_CONNECTED) {
        mount_role = LBL_OK;
    } else if (mount_state == FINDER_MOUNT_NOT_CONNECTED ||
               mount_state == FINDER_MOUNT_CHECKING) {
        mount_role = LBL_INFO;
    }
    sys_set_row(g_sys_cam_vals[1], cam_cache[1],
                finder_camera_mount_state_text(mount_state), mount_role);
    if (snap->exp_avail) {
        format_exp_value(text, sizeof(text), snap->exp_value);
    } else {
        snprintf(text, sizeof(text), "N/A");
    }
    sys_set_row(g_sys_cam_vals[2], cam_cache[2], text,
                snap->exp_avail ? LBL_TEXT : LBL_DIM);
    if (snap->gain_avail) {
        format_gain_value(text, sizeof(text), snap->gain_value);
    } else {
        snprintf(text, sizeof(text), "N/A");
    }
    sys_set_row(g_sys_cam_vals[3], cam_cache[3], text,
                snap->gain_avail ? LBL_TEXT : LBL_DIM);
    sys_set_row(g_sys_cam_vals[4], cam_cache[4],
                finder_diag_layer_value(rep, FINDER_DIAG_LAYER_PREVIEW),
                diag_state_role(rep->layers[FINDER_DIAG_LAYER_PREVIEW].state));
    if (rep->preview.have_new_source && rep->preview.new_frame_age_ms >= 0) {
        if (rep->preview.new_frame_age_ms < 100) {
            snprintf(text, sizeof(text), "<0.1 s");
        } else {
            snprintf(text, sizeof(text), "%.1f s",
                     (double)rep->preview.new_frame_age_ms / 1000.0);
        }
        sys_set_row(g_sys_cam_vals[5], cam_cache[5], text, LBL_TEXT);
    } else {
        sys_set_row(g_sys_cam_vals[5], cam_cache[5], "N/A", LBL_DIM);
    }
    if (rep->preview.update_fps >= 0.0f) {
        snprintf(text, sizeof(text), "%.1f", (double)rep->preview.update_fps);
        sys_set_row(g_sys_cam_vals[6], cam_cache[6], text, LBL_TEXT);
    } else {
        sys_set_row(g_sys_cam_vals[6], cam_cache[6], "N/A", LBL_DIM);
    }
    if (rep->preview.source_fps_known && rep->preview.source_fps >= 0.0f) {
        snprintf(text, sizeof(text), "%.1f", (double)rep->preview.source_fps);
        sys_set_row(g_sys_cam_vals[7], cam_cache[7], text, LBL_TEXT);
    } else {
        /* No reliable source-frame identity: never invent a camera FPS. */
        sys_set_row(g_sys_cam_vals[7], cam_cache[7], "N/A", LBL_DIM);
    }
    snprintf(text, sizeof(text), "Decode %u | Transport %u",
             (unsigned)rep->preview.decode_errors,
             (unsigned)rep->preview.transport_errors);
    sys_set_row(g_sys_cam_vals[8], cam_cache[8], text,
                (rep->preview.decode_errors || rep->preview.transport_errors)
                    ? LBL_INFO : LBL_TEXT);

    sys_set_row(g_sys_dev_vals[0], dev_cache[0], FINDER_FIRMWARE_VERSION, LBL_TEXT);
    const char *adapter_build = rep->layers[FINDER_DIAG_LAYER_ADAPTER].detail;
    if (adapter_build[0] == '\0') {
        adapter_build = snap->adapter_build[0] != '\0' ? snap->adapter_build : NULL;
    }
    sys_set_row(g_sys_dev_vals[1], dev_cache[1],
                adapter_build != NULL ? adapter_build : "Unknown",
                adapter_build != NULL ? LBL_TEXT : LBL_DIM);
    uint64_t up_s = (uint64_t)(esp_timer_get_time() / 1000000LL);
    snprintf(text, sizeof(text), "%02u:%02u:%02u",
             (unsigned)((up_s / 3600u) % 100u), (unsigned)((up_s / 60u) % 60u),
             (unsigned)(up_s % 60u));
    sys_set_row(g_sys_dev_vals[2], dev_cache[2], text, LBL_TEXT);
    snprintf(text, sizeof(text), "%u KB",
             (unsigned)(heap_caps_get_free_size(MALLOC_CAP_8BIT) / 1024u));
    sys_set_row(g_sys_dev_vals[3], dev_cache[3], text, LBL_TEXT);
    snprintf(text, sizeof(text), "%.1f MB",
             (double)heap_caps_get_free_size(MALLOC_CAP_SPIRAM) / (1024.0 * 1024.0));
    sys_set_row(g_sys_dev_vals[4], dev_cache[4], text, LBL_TEXT);
}

static void sys_refresh_cb(lv_event_t *e)
{
    (void)e;
    s_diag_refresh_now = true;
    s_camera_refresh_now = true;
    g_last_activity_tick = lv_tick_get();
}

static void sys_retry_preview_cb(lv_event_t *e)
{
    (void)e;
    if (usb_link_state() == LINK_STATE_PAIRED) {
        s_preview_retry_gen++;
        state_set_message_prio("Restoring preview...", FINDER_MSG_PRIO_PREVIEW);
    } else {
        state_set_message_prio("Preview unavailable: not paired", FINDER_MSG_PRIO_PREVIEW);
    }
    g_last_activity_tick = lv_tick_get();
}

static void sys_page_open_cb(lv_event_t *e)
{
    (void)e;
    if (g_calibrating) {
        return;
    }
    g_params_open = false;
    g_param_kind = 0;
    if (g_param_modal != NULL) lv_obj_add_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_modal != NULL) lv_obj_add_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_overlay_modal != NULL) lv_obj_add_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_alignment_modal != NULL) lv_obj_add_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_view_modal != NULL) lv_obj_add_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN);
    target_modal_hide_only();
    g_align_reset_armed = false;
    /* Keep preview running while System Status is open so Preview/FPS/age
     * rows reflect live evidence and Retry preview has an immediate effect. */
    g_preview_pause = false;
    s_sys_open = true;
    g_modal_open = true;
    s_diag_refresh_now = true;
    s_camera_refresh_now = true;
    finder_tap_reset(&g_tap);
    refresh_modal_ui();
    if (g_sys_modal != NULL) {
        lv_obj_remove_flag(g_sys_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_sys_modal);
    }
    g_last_activity_tick = lv_tick_get();
}

static void sys_page_back_cb(lv_event_t *e)
{
    (void)e;
    if (g_sys_modal != NULL) {
        lv_obj_add_flag(g_sys_modal, LV_OBJ_FLAG_HIDDEN);
    }
    s_sys_open = false;
    g_preview_pause = true;
    g_modal_open = true;
    finder_tap_reset(&g_tap);
    refresh_modal_ui();
    if (g_modal != NULL) {
        lv_obj_remove_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_modal);
    }
    g_last_activity_tick = lv_tick_get();
}

static void sys_make_row(lv_obj_t *parent, const char *name, int y,
                         lv_obj_t **value_out)
{
    lv_obj_t *label = make_label(parent, name, 20, y, LBL_DIM);
    lv_obj_set_width(label, 124);
    lv_obj_set_style_text_font(label, &lv_font_montserrat_14, 0);
    lv_obj_t *value = make_label(parent, "--", 150, y, LBL_DIM);
    lv_obj_set_width(value, 516);
    lv_obj_set_style_text_font(value, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(value, LV_LABEL_LONG_MODE_DOTS);
    *value_out = value;
}

static void build_sys_status_modal(lv_obj_t *scr)
{
    const theme_palette_t *p = pal();
    g_sys_modal = lv_obj_create(scr);
    lv_obj_remove_style_all(g_sys_modal);
    lv_obj_set_pos(g_sys_modal, 0, 0);
    lv_obj_set_size(g_sys_modal, SCREEN_W, SCREEN_H);
    lv_obj_set_style_bg_color(g_sys_modal, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_sys_modal, LV_OPA_COVER, 0);
    lv_obj_remove_flag(g_sys_modal, LV_OBJ_FLAG_SCROLLABLE);

    g_sys_panel = lv_obj_create(g_sys_modal);
    lv_obj_remove_style_all(g_sys_panel);
    lv_obj_set_pos(g_sys_panel, 16, 12);
    lv_obj_set_size(g_sys_panel, 688, 696);
    lv_obj_set_style_bg_color(g_sys_panel, lv_color_hex(p->panel), 0);
    lv_obj_set_style_bg_opa(g_sys_panel, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(g_sys_panel, 2, 0);
    lv_obj_set_style_border_color(g_sys_panel, lv_color_hex(p->border), 0);
    lv_obj_set_style_radius(g_sys_panel, 14, 0);
    lv_obj_remove_flag(g_sys_panel, LV_OBJ_FLAG_SCROLLABLE);

    lv_obj_t *title = make_label(g_sys_panel, "System Status", 20, 12, LBL_ACCENT);
    lv_obj_set_style_text_font(title, &lv_font_montserrat_20, 0);
    lv_obj_t *back = make_button(g_sys_panel, "Back", 350, 8, 116, 44,
                                 sys_page_back_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(back, 0), &lv_font_montserrat_16, 0);

    static const char *const conn_names[7] = {"USB", "Relay", "Auth", "Gateway",
                                              "SharpCap", "Adapter", "Last error"};
    static const char *const cam_names[9] = {"Camera", "Mount", "Exposure", "Gain",
                                             "Preview", "Frame age", "Update FPS",
                                             "Source FPS", "Errors"};
    static const char *const dev_names[5] = {"Firmware", "Adapter build", "Uptime",
                                             "Free heap", "Free PSRAM"};

    lv_obj_t *sec = make_label(g_sys_panel, "CONNECTION", 20, 56, LBL_ACCENT);
    lv_obj_set_style_text_font(sec, &lv_font_montserrat_14, 0);
    for (int i = 0; i < 7; i++) {
        sys_make_row(g_sys_panel, conn_names[i], 78 + i * 22, &g_sys_conn_vals[i]);
    }
    sec = make_label(g_sys_panel, "CAMERA", 20, 238, LBL_ACCENT);
    lv_obj_set_style_text_font(sec, &lv_font_montserrat_14, 0);
    for (int i = 0; i < 9; i++) {
        sys_make_row(g_sys_panel, cam_names[i], 260 + i * 20, &g_sys_cam_vals[i]);
    }
    sec = make_label(g_sys_panel, "DEVICE", 20, 448, LBL_ACCENT);
    lv_obj_set_style_text_font(sec, &lv_font_montserrat_14, 0);
    for (int i = 0; i < 5; i++) {
        sys_make_row(g_sys_panel, dev_names[i], 470 + i * 20, &g_sys_dev_vals[i]);
    }
    lv_obj_t *refresh = make_button(g_sys_panel, "Refresh status", 20, 634, 300, 46,
                                    sys_refresh_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(refresh, 0), &lv_font_montserrat_16, 0);
    lv_obj_t *retry = make_button(g_sys_panel, "Retry preview", 388, 634, 280, 46,
                                  sys_retry_preview_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(retry, 0), &lv_font_montserrat_16, 0);

    lv_obj_add_flag(g_sys_modal, LV_OBJ_FLAG_HIDDEN);
}

/* ---------- Phase 12B: camera selection / hardware startup UI ----------- */

typedef struct {
    finder_camera_phase_t phase;
    bool list_loaded;
    bool list_available;
    bool list_loading;
    bool list_truncated;
    bool selected_known;
    bool selected_has_id;
    char selected_name[FINDER_CAMERA_NAME_MAX];
    char selected_id[FINDER_CAMERA_ID_MAX];
    bool pref_valid;
    char pref_name[FINDER_CAMERA_NAME_MAX];
    bool target_valid;
    char target_name[FINDER_CAMERA_NAME_MAX];
    char note[FINDER_CAMERA_NOTE_MAX];
    char list_error[FINDER_CAMERA_NOTE_MAX];
    int count;
    int total_count;
    int page_count;
    int entry_pos[FINDER_CAMERA_PAGE_SIZE];
    char row_name[FINDER_CAMERA_PAGE_SIZE][FINDER_CAMERA_NAME_MAX];
    bool row_last[FINDER_CAMERA_PAGE_SIZE];
    bool row_selected[FINDER_CAMERA_PAGE_SIZE];
    bool valid[FINDER_CAMERA_PAGE_SIZE];
} camera_ui_view_t;

static void camera_copy_ui_view(camera_ui_view_t *v)
{
    memset(v, 0, sizeof(*v));
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_camera_model_t *m = &s_camera_model;
    v->phase = m->phase;
    v->list_loaded = m->list_loaded;
    v->list_available = m->list_available;
    v->list_loading = m->list_loading;
    v->list_truncated = m->list_truncated;
    v->selected_known = m->selected_known;
    v->selected_has_id = m->selected_has_id;
    snprintf(v->selected_name, sizeof(v->selected_name), "%s", m->selected_name);
    snprintf(v->selected_id, sizeof(v->selected_id), "%s", m->selected_device_id);
    v->pref_valid = m->pref.valid;
    snprintf(v->pref_name, sizeof(v->pref_name), "%s", m->pref.device_name);
    v->target_valid = m->target_valid;
    snprintf(v->target_name, sizeof(v->target_name), "%s", m->target_name);
    snprintf(v->note, sizeof(v->note), "%s", m->note);
    snprintf(v->list_error, sizeof(v->list_error), "%s", m->list_error);
    v->count = m->count;
    v->total_count = m->total_count;
    int pages = (m->count + FINDER_CAMERA_PAGE_SIZE - 1) / FINDER_CAMERA_PAGE_SIZE;
    if (pages < 0) pages = 0;
    v->page_count = pages;
    if (s_camera_page >= pages) {
        s_camera_page = pages > 0 ? pages - 1 : 0;
    }
    if (s_camera_page < 0) {
        s_camera_page = 0;
    }
    int last = finder_camera_last_used_entry(m);
    for (int i = 0; i < FINDER_CAMERA_PAGE_SIZE; i++) {
        int display_pos = s_camera_page * FINDER_CAMERA_PAGE_SIZE + i;
        int entry_pos = finder_camera_display_entry(m, display_pos);
        if (entry_pos < 0) {
            continue;
        }
        v->valid[i] = true;
        v->entry_pos[i] = entry_pos;
        const finder_camera_entry_t *e = &m->entries[entry_pos];
        snprintf(v->row_name[i], sizeof(v->row_name[i]), "%s", e->device_name);
        v->row_last[i] = (entry_pos == last);
        v->row_selected[i] = e->selected ||
            (v->selected_known && (m->selected_has_id
                ? (e->has_id && strcmp(e->device_id, m->selected_device_id) == 0)
                : strcmp(e->device_name, v->selected_name) == 0));
    }
    xSemaphoreGive(s_state_lock);
}

static void camera_hide_all_pages(void)
{
    if (g_cam_confirm_modal != NULL) {
        lv_obj_add_flag(g_cam_confirm_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_camera_picker_modal != NULL) {
        lv_obj_add_flag(g_camera_picker_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_camera_modal != NULL) {
        lv_obj_add_flag(g_camera_modal, LV_OBJ_FLAG_HIDDEN);
    }
}

static void camera_row_update(lv_obj_t *row, lv_obj_t *badge_lbl, char *name_cache,
                              char *badge_cache, const char *name, const char *badge_text,
                              bool enabled)
{
    if (row == NULL) {
        return;
    }
    lv_obj_t *label = lv_obj_get_child(row, 0);
    if (label != NULL && name_cache != NULL) {
        ui_set_label_cached(label, name_cache, FINDER_CAMERA_NAME_MAX + 24,
                            name != NULL ? name : "");
    }
    if (badge_lbl != NULL) {
        ui_set_label_cached(badge_lbl, badge_cache, 48,
                            badge_text != NULL ? badge_text : "");
        if (badge_text == NULL || badge_text[0] == '\0') {
            lv_obj_add_flag(badge_lbl, LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_remove_flag(badge_lbl, LV_OBJ_FLAG_HIDDEN);
        }
    }
    if (enabled) {
        lv_obj_remove_state(row, LV_STATE_DISABLED);
    } else {
        lv_obj_add_state(row, LV_STATE_DISABLED);
    }
}

static void camera_update_rows(lv_obj_t *rows[FINDER_CAMERA_PAGE_SIZE],
                               lv_obj_t *badges[FINDER_CAMERA_PAGE_SIZE],
                               char caches[FINDER_CAMERA_PAGE_SIZE][FINDER_CAMERA_NAME_MAX + 24],
                               char badge_caches[FINDER_CAMERA_PAGE_SIZE][48],
                               const camera_ui_view_t *v, bool allow_select)
{
    for (int i = 0; i < FINDER_CAMERA_PAGE_SIZE; i++) {
        if (rows[i] == NULL) {
            continue;
        }
        if (!v->valid[i]) {
            lv_obj_add_flag(rows[i], LV_OBJ_FLAG_HIDDEN);
            if (badges[i] != NULL) {
                lv_obj_add_flag(badges[i], LV_OBJ_FLAG_HIDDEN);
            }
            continue;
        }
        lv_obj_remove_flag(rows[i], LV_OBJ_FLAG_HIDDEN);
        char badge[48] = "";
        bool current = v->row_selected[i] && v->phase == FINDER_CAM_PHASE_READY;
        if (current && v->row_last[i]) {
            snprintf(badge, sizeof(badge), "Current - Last used");
        } else if (current) {
            snprintf(badge, sizeof(badge), "Current");
        } else if (v->row_selected[i] && v->row_last[i]) {
            snprintf(badge, sizeof(badge), "Selected - Last used");
        } else if (v->row_selected[i]) {
            snprintf(badge, sizeof(badge), "Selected");
        } else if (v->row_last[i]) {
            snprintf(badge, sizeof(badge), "Last used");
        }
        bool enabled = allow_select && !current;
        camera_row_update(rows[i], badges[i], caches[i], badge_caches[i],
                          v->row_name[i], badge, enabled);
        /* Store the page-relative-to-global display position, not the
         * visible row slot.  Callbacks resolve display positions through
         * finder_camera_display_entry() (last-used-first order); storing the
         * slot made every page after the first select cameras from page 1
         * (14R6-C real-board finding). */
        int display_pos = s_camera_page * FINDER_CAMERA_PAGE_SIZE + i;
        lv_obj_set_user_data(rows[i], (void *)(intptr_t)display_pos);
    }
}

static void camera_page_prev_next(bool next)
{
    camera_ui_view_t v;
    camera_copy_ui_view(&v);
    if (next) {
        if (s_camera_page + 1 < v.page_count) {
            s_camera_page++;
        }
    } else if (s_camera_page > 0) {
        s_camera_page--;
    }
    refresh_camera_ui(NULL, false, NULL);
}

static void cam_pick_prev_cb(lv_event_t *e) { (void)e; camera_page_prev_next(false); }
static void cam_pick_next_cb(lv_event_t *e) { (void)e; camera_page_prev_next(true); }
static void cam_pick_refresh_cb(lv_event_t *e)
{
    (void)e;
    if (usb_link_state() == LINK_STATE_PAIRED) {
        send_ui_cmd(CMD_CAMERA_LIST, 0);
        state_set_message("Refreshing camera list...");
    }
}

static void cam_pick_row_cb(lv_event_t *e);
static void cam_picker_row_cb(lv_event_t *e);

static void camera_choose_display_pos(int display_pos)
{
    if (g_modal_syncing) {
        return;
    }
    camera_ui_view_t v;
    camera_copy_ui_view(&v);
    if (v.phase == FINDER_CAM_PHASE_OPEN_PENDING ||
        v.phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED ||
        v.phase == FINDER_CAM_PHASE_CAMERA_SELECTED ||
        v.phase == FINDER_CAM_PHASE_WAITING_FOR_FRAME ||
        v.phase == FINDER_CAM_PHASE_OPEN_CONFIRM) {
        return;   /* prevent rapid repeat taps spawning concurrent selects */
    }
    bool change = (v.phase == FINDER_CAM_PHASE_READY);
    bool ok = false;
    char target[FINDER_CAMERA_NAME_MAX] = "";
    char already[FINDER_CAMERA_NAME_MAX] = "";
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    int entry_pos = finder_camera_display_entry(&s_camera_model, display_pos);
    if (entry_pos >= 0) {
        finder_camera_entry_t *entry = &s_camera_model.entries[entry_pos];
        bool is_current = entry->selected ||
            (s_camera_model.selected_known &&
             (s_camera_model.selected_has_id
                  ? (entry->has_id &&
                     strcmp(entry->device_id, s_camera_model.selected_device_id) == 0)
                  : strcmp(entry->device_name, s_camera_model.selected_name) == 0));
        if (is_current && s_camera_model.phase == FINDER_CAM_PHASE_READY) {
            snprintf(already, sizeof(already), "%s", entry->device_name);
            ok = false;
        } else {
            ok = finder_camera_begin_confirm(&s_camera_model, entry_pos);
            if (ok) {
                snprintf(target, sizeof(target), "%s",
                         s_camera_model.target_name);
            }
        }
    }
    xSemaphoreGive(s_state_lock);
    if (!ok) {
        if (already[0] != '\0') {
            state_set_message("Camera is already open");
        }
        return;
    }
    s_cam_confirm_change = change;
    if (g_cam_confirm_name != NULL) {
        lv_label_set_text(g_cam_confirm_name, target);
    }
    if (g_cam_confirm_warn != NULL) {
        lv_label_set_text(g_cam_confirm_warn, change
            ? "Changing camera interrupts live preview. Old plate-solve results become invalid; "
              "electronic alignment must be rechecked for the new camera. SharpCap may reinitialize "
              "hardware and auto-connect preconfigured hardware (mount, focuser, filter wheel)."
            : "SharpCap will open the selected camera. SharpCap may also connect preconfigured "
              "hardware (mount, focuser, filter wheel). The device never sends mount or focuser "
              "connection commands. Live preview starts after the camera opens.");
    }
    if (g_camera_picker_modal != NULL) {
        lv_obj_add_flag(g_camera_picker_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_camera_modal != NULL) {
        lv_obj_add_flag(g_camera_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_modal != NULL) {
        lv_obj_add_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_cam_confirm_modal != NULL) {
        lv_obj_remove_flag(g_cam_confirm_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_cam_confirm_modal);
    }
    g_preview_pause = true;
    g_modal_open = true;
    finder_tap_reset(&g_tap);
    g_last_activity_tick = lv_tick_get();
}

static void cam_pick_row_cb(lv_event_t *e)
{
    lv_obj_t *btn = lv_event_get_target(e);
    camera_choose_display_pos((int)(intptr_t)lv_obj_get_user_data(btn));
}

static void cam_picker_row_cb(lv_event_t *e)
{
    lv_obj_t *btn = lv_event_get_target(e);
    camera_choose_display_pos((int)(intptr_t)lv_obj_get_user_data(btn));
}

static void cam_confirm_cancel_cb(lv_event_t *e)
{
    (void)e;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_camera_cancel_confirm(&s_camera_model);
    xSemaphoreGive(s_state_lock);
    if (g_cam_confirm_modal != NULL) {
        lv_obj_add_flag(g_cam_confirm_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (s_cam_confirm_change) {
        if (g_camera_modal != NULL) {
            lv_obj_remove_flag(g_camera_modal, LV_OBJ_FLAG_HIDDEN);
            lv_obj_move_foreground(g_camera_modal);
        }
        g_preview_pause = true;
    } else {
        g_preview_pause = false;
    }
    g_modal_open = modal_any_open();
    finder_tap_reset(&g_tap);
    g_last_activity_tick = lv_tick_get();
}

static void cam_confirm_open_cb(lv_event_t *e)
{
    (void)e;
    bool pending = false;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    pending = s_camera_model.phase == FINDER_CAM_PHASE_OPEN_CONFIRM;
    xSemaphoreGive(s_state_lock);
    if (!pending) {
        return;
    }
    if (g_cam_confirm_modal != NULL) {
        lv_obj_add_flag(g_cam_confirm_modal, LV_OBJ_FLAG_HIDDEN);
    }
    camera_hide_all_pages();
    if (g_cam_pick_panel != NULL) {
        lv_obj_add_flag(g_cam_pick_panel, LV_OBJ_FLAG_HIDDEN);
    }
    g_params_open = false;
    g_preview_pause = false;
    s_startup_ui_visible = true;
    if (g_startup_modal != NULL) {
        lv_obj_remove_flag(g_startup_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_startup_modal);
    }
#if FINDER_SIM_STOP_ENABLED
    /* Page switch: new generation (stale press edges dropped); STOP stays
     * visible on STARTING HARDWARE with the same position and hit rect. */
    stop_page_generation_bump();
    stop_modal_shown(g_startup_modal);
#endif
    g_modal_open = true;
    finder_tap_reset(&g_tap);
    g_last_activity_tick = lv_tick_get();
    state_set_message("Opening camera...");
    send_ui_cmd(CMD_CAMERA_CONFIRM, 0);
}

static void camera_page_open_cb(lv_event_t *e)
{
    (void)e;
    if (g_calibrating) {
        return;
    }
    g_params_open = false;
    g_param_kind = 0;
    if (g_param_modal != NULL) lv_obj_add_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_modal != NULL) lv_obj_add_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_overlay_modal != NULL) lv_obj_add_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_alignment_modal != NULL) lv_obj_add_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_view_modal != NULL) lv_obj_add_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_sys_modal != NULL) lv_obj_add_flag(g_sys_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_camera_picker_modal != NULL) lv_obj_add_flag(g_camera_picker_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_cam_confirm_modal != NULL) lv_obj_add_flag(g_cam_confirm_modal, LV_OBJ_FLAG_HIDDEN);
    target_modal_hide_only();
    g_preview_pause = true;
    g_modal_open = true;
    finder_tap_reset(&g_tap);
    if (g_camera_modal != NULL) {
        lv_obj_remove_flag(g_camera_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_camera_modal);
    }
    g_last_activity_tick = lv_tick_get();
}

static void camera_page_back_cb(lv_event_t *e)
{
    (void)e;
    if (g_camera_modal != NULL) {
        lv_obj_add_flag(g_camera_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_camera_picker_modal != NULL) {
        lv_obj_add_flag(g_camera_picker_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_cam_confirm_modal != NULL) {
        lv_obj_add_flag(g_cam_confirm_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_modal != NULL) {
        lv_obj_remove_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_modal);
    }
    g_preview_pause = true;
    g_modal_open = modal_any_open();
    finder_tap_reset(&g_tap);
    g_last_activity_tick = lv_tick_get();
}

static void camera_page_change_cb(lv_event_t *e)
{
    (void)e;
    if (g_camera_modal != NULL) {
        lv_obj_add_flag(g_camera_modal, LV_OBJ_FLAG_HIDDEN);
    }
    s_camera_page = 0;
    if (g_camera_picker_modal != NULL) {
        lv_obj_remove_flag(g_camera_picker_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_camera_picker_modal);
    }
    g_preview_pause = true;
    g_modal_open = true;
    finder_tap_reset(&g_tap);
    g_last_activity_tick = lv_tick_get();
    if (usb_link_state() == LINK_STATE_PAIRED) {
        send_ui_cmd(CMD_CAMERA_LIST, 0);
    }
}

static void camera_picker_back_cb(lv_event_t *e)
{
    (void)e;
    if (g_camera_picker_modal != NULL) {
        lv_obj_add_flag(g_camera_picker_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_camera_modal != NULL) {
        lv_obj_remove_flag(g_camera_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_camera_modal);
    }
    g_preview_pause = true;
    g_modal_open = true;
    finder_tap_reset(&g_tap);
    g_last_activity_tick = lv_tick_get();
}

static void camera_page_refresh_cb(lv_event_t *e)
{
    (void)e;
    if (usb_link_state() == LINK_STATE_PAIRED) {
        send_ui_cmd(CMD_CAMERA_LIST, 0);
        state_set_message("Refreshing camera list...");
    }
}

static void startup_retry_cb(lv_event_t *e)
{
    (void)e;
    finder_camera_phase_t phase;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    phase = s_camera_model.phase;
    xSemaphoreGive(s_state_lock);
    if (phase == FINDER_CAM_PHASE_WAITING_FOR_FRAME) {
        s_preview_retry_gen++;
        state_set_message_prio("Restoring preview...", FINDER_MSG_PRIO_PREVIEW);
        g_last_activity_tick = lv_tick_get();
        return;
    }
    if (phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED ||
        phase == FINDER_CAM_PHASE_ERROR) {
        state_set_message("Retrying camera open...");
        send_ui_cmd(CMD_CAMERA_RETRY, 0);
    }
    g_last_activity_tick = lv_tick_get();
}

static void startup_close_cb(lv_event_t *e)
{
    (void)e;
    finder_camera_phase_t phase;
    bool target = false;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    phase = s_camera_model.phase;
    target = s_camera_model.target_valid;
    xSemaphoreGive(s_state_lock);
    if (phase == FINDER_CAM_PHASE_OPEN_PENDING ||
        phase == FINDER_CAM_PHASE_CAMERA_SELECTED) {
        return;   /* request in flight; wait for real result */
    }
    if ((phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED ||
         phase == FINDER_CAM_PHASE_ERROR) && target) {
        send_ui_cmd(CMD_CAMERA_ABORT, 0);
    }
    if (phase == FINDER_CAM_PHASE_ERROR && !target &&
        g_startup_modal != NULL) {
        lv_obj_add_flag(g_startup_modal, LV_OBJ_FLAG_HIDDEN);
    }
    s_startup_ui_visible = false;
    if (g_startup_modal != NULL) {
        lv_obj_add_flag(g_startup_modal, LV_OBJ_FLAG_HIDDEN);
    }
#if FINDER_SIM_STOP_ENABLED
    stop_page_generation_bump();
#endif
    g_modal_open = modal_any_open();
    finder_tap_reset(&g_tap);
    g_last_activity_tick = lv_tick_get();
}

static lv_obj_t *camera_make_panel(lv_obj_t *modal, int y, int h)
{
    const theme_palette_t *p = pal();
    lv_obj_t *panel = lv_obj_create(modal);
    lv_obj_remove_style_all(panel);
#if FINDER_SIM_STOP_ENABLED
    /* SIM only: the modal is cropped to y 84..720 (see stop_modal_shown),
     * so a panel starting in the top strip moves down by 32 px to keep its
     * title row below the STOP block.  The 420 px confirm panel (y 150) is
     * untouched and fits inside the cropped page (150+420=570 <= 636). */
    if (y < FINDER_STOP_SHIFT_Y) {
        y += FINDER_CROP_DY;
    }
#endif
    lv_obj_set_pos(panel, 16, y);
    lv_obj_set_size(panel, 688, h);
    lv_obj_set_style_bg_color(panel, lv_color_hex(p->panel), 0);
    lv_obj_set_style_bg_opa(panel, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(panel, 2, 0);
    lv_obj_set_style_border_color(panel, lv_color_hex(p->border), 0);
    lv_obj_set_style_radius(panel, 14, 0);
    lv_obj_remove_flag(panel, LV_OBJ_FLAG_SCROLLABLE);
    return panel;
}

static lv_obj_t *camera_make_row(lv_obj_t *parent, int y, lv_event_cb_t cb,
                                 lv_obj_t **badge_out)
{
    lv_obj_t *row = make_button(parent, "", 20, y, 648, 82, cb);
    lv_obj_t *label = lv_obj_get_child(row, 0);
    if (label != NULL) {
        lv_obj_align(label, LV_ALIGN_LEFT_MID, 18, -12);
        lv_obj_set_width(label, 610);
        lv_obj_set_style_text_align(label, LV_TEXT_ALIGN_LEFT, 0);
        lv_label_set_long_mode(label, LV_LABEL_LONG_MODE_DOTS);
        lv_obj_set_style_text_font(label, &lv_font_montserrat_16, 0);
    }
    lv_obj_t *badge = make_label(row, "", 18, 52, LBL_DIM);
    lv_obj_set_style_text_font(badge, &lv_font_montserrat_14, 0);
    lv_obj_add_flag(badge, LV_OBJ_FLAG_HIDDEN);
    if (badge_out != NULL) {
        *badge_out = badge;
    }
    return row;
}

static void build_camera_ui(lv_obj_t *scr)
{
    const theme_palette_t *p = pal();

    /* 1) No-camera SELECT CAMERA panel inside the preview area.  Built once;
     * refresh only updates labels/visibility, never rebuilds the UI. */
    g_cam_pick_panel = lv_obj_create(g_preview);
    lv_obj_remove_style_all(g_cam_pick_panel);
    lv_obj_set_pos(g_cam_pick_panel, 0, 0);
    lv_obj_set_size(g_cam_pick_panel, SCREEN_W, PREVIEW_H);
    lv_obj_set_style_bg_color(g_cam_pick_panel, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_cam_pick_panel, LV_OPA_COVER, 0);
    lv_obj_remove_flag(g_cam_pick_panel, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(g_cam_pick_panel, LV_OBJ_FLAG_HIDDEN);
    lv_obj_t *title = make_label(g_cam_pick_panel, "SELECT CAMERA", 22, 14, LBL_ACCENT);
    lv_obj_set_style_text_font(title, &lv_font_montserrat_20, 0);
    g_cam_pick_sub = make_label(g_cam_pick_panel,
        "Choose a camera for SharpCap to open. Opening may also connect preconfigured hardware.",
        22, 46, LBL_DIM);
    lv_obj_set_width(g_cam_pick_sub, 676);
    lv_obj_set_height(g_cam_pick_sub, 38);
    lv_obj_set_style_text_font(g_cam_pick_sub, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_cam_pick_sub, LV_LABEL_LONG_MODE_WRAP);
    g_cam_pick_note = make_label(g_cam_pick_panel, "", 22, 86, LBL_INFO);
    lv_obj_set_width(g_cam_pick_note, 676);
    lv_obj_set_style_text_font(g_cam_pick_note, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_cam_pick_note, LV_LABEL_LONG_MODE_DOTS);
    for (int i = 0; i < FINDER_CAMERA_PAGE_SIZE; i++) {
        g_cam_pick_rows[i] = camera_make_row(g_cam_pick_panel, 116 + i * 88,
                                             cam_pick_row_cb, &g_cam_pick_badges[i]);
        lv_obj_add_flag(g_cam_pick_rows[i], LV_OBJ_FLAG_HIDDEN);
    }
    g_cam_pick_refresh = make_button(g_cam_pick_panel, "REFRESH", 20, 476, 190, 52,
                                     cam_pick_refresh_cb);
    g_cam_pick_prev = make_button(g_cam_pick_panel, "Prev", 222, 476, 130, 52,
                                  cam_pick_prev_cb);
    g_cam_pick_page = make_label(g_cam_pick_panel, "", 360, 492, LBL_TEXT);
    lv_obj_set_width(g_cam_pick_page, 120);
    lv_obj_set_style_text_align(g_cam_pick_page, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_set_style_text_font(g_cam_pick_page, &lv_font_montserrat_16, 0);
    g_cam_pick_next = make_button(g_cam_pick_panel, "Next", 490, 476, 150, 52,
                                  cam_pick_next_cb);

    /* 2) Settings -> Camera page. */
    g_camera_modal = lv_obj_create(scr);
    lv_obj_remove_style_all(g_camera_modal);
    lv_obj_set_pos(g_camera_modal, 0, 0);
    lv_obj_set_size(g_camera_modal, SCREEN_W, SCREEN_H);
    lv_obj_set_style_bg_color(g_camera_modal, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_camera_modal, LV_OPA_COVER, 0);
    lv_obj_remove_flag(g_camera_modal, LV_OBJ_FLAG_SCROLLABLE);
    g_camera_panel = camera_make_panel(g_camera_modal, 12, 696);
    title = make_label(g_camera_panel, "Camera", 20, 12, LBL_ACCENT);
    lv_obj_set_style_text_font(title, &lv_font_montserrat_20, 0);
    lv_obj_t *back = make_button(g_camera_panel, "Back", 350, 8, 116, 44,
                                 camera_page_back_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(back, 0), &lv_font_montserrat_16, 0);
    g_camera_page_current = make_label(g_camera_panel, "Current: --", 20, 70, LBL_TEXT);
    lv_obj_set_width(g_camera_page_current, 648);
    lv_obj_set_style_text_font(g_camera_page_current, &lv_font_montserrat_16, 0);
    lv_label_set_long_mode(g_camera_page_current, LV_LABEL_LONG_MODE_DOTS);
    g_camera_page_status = make_label(g_camera_panel, "Status: --", 20, 104, LBL_INFO);
    lv_obj_set_width(g_camera_page_status, 648);
    lv_obj_set_style_text_font(g_camera_page_status, &lv_font_montserrat_16, 0);
    lv_label_set_long_mode(g_camera_page_status, LV_LABEL_LONG_MODE_DOTS);
    g_camera_page_last = make_label(g_camera_panel, "Last used: --", 20, 138, LBL_DIM);
    lv_obj_set_width(g_camera_page_last, 648);
    lv_obj_set_style_text_font(g_camera_page_last, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_camera_page_last, LV_LABEL_LONG_MODE_DOTS);
    g_camera_page_note = make_label(g_camera_panel,
        "SharpCap owns camera drivers and selection. Opening a camera may also connect "
        "preconfigured hardware (mount, focuser, filter wheel) using SharpCap's own settings. "
        "TouchUI Finder never sends mount/focuser connection or movement commands, and never "
        "changes SharpCap auto-connect preferences.\n\n"
        "Changing camera interrupts preview; old solves become invalid and alignment must be "
        "rechecked. The last-used camera is only a preference and never opens automatically.",
        20, 178, LBL_DIM);
    lv_obj_set_width(g_camera_page_note, 648);
    lv_obj_set_height(g_camera_page_note, 156);
    lv_obj_set_style_text_font(g_camera_page_note, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_camera_page_note, LV_LABEL_LONG_MODE_WRAP);
    g_camera_page_change = make_button(g_camera_panel, "Change Camera...", 20, 352, 300, 58,
                                       camera_page_change_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_camera_page_change, 0),
                               &lv_font_montserrat_16, 0);
    g_camera_page_refresh = make_button(g_camera_panel, "Refresh List", 340, 352, 220, 58,
                                        camera_page_refresh_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_camera_page_refresh, 0),
                               &lv_font_montserrat_16, 0);
    lv_obj_add_flag(g_camera_modal, LV_OBJ_FLAG_HIDDEN);

    /* 3) Change Camera picker page. */
    g_camera_picker_modal = lv_obj_create(scr);
    lv_obj_remove_style_all(g_camera_picker_modal);
    lv_obj_set_pos(g_camera_picker_modal, 0, 0);
    lv_obj_set_size(g_camera_picker_modal, SCREEN_W, SCREEN_H);
    lv_obj_set_style_bg_color(g_camera_picker_modal, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_camera_picker_modal, LV_OPA_COVER, 0);
    lv_obj_remove_flag(g_camera_picker_modal, LV_OBJ_FLAG_SCROLLABLE);
    g_camera_picker_panel = camera_make_panel(g_camera_picker_modal, 12, 696);
    title = make_label(g_camera_picker_panel, "Select Camera", 20, 12, LBL_ACCENT);
    lv_obj_set_style_text_font(title, &lv_font_montserrat_20, 0);
    back = make_button(g_camera_picker_panel, "Back", 350, 8, 116, 44,
                       camera_picker_back_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(back, 0), &lv_font_montserrat_16, 0);
    g_camera_picker_sub = make_label(g_camera_picker_panel,
        "SharpCap camera list (original order; last used first).",
        20, 58, LBL_DIM);
    lv_obj_set_width(g_camera_picker_sub, 648);
    lv_obj_set_style_text_font(g_camera_picker_sub, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_camera_picker_sub, LV_LABEL_LONG_MODE_DOTS);
    for (int i = 0; i < FINDER_CAMERA_PAGE_SIZE; i++) {
        g_camera_picker_rows[i] = camera_make_row(g_camera_picker_panel, 88 + i * 88,
                                                  cam_picker_row_cb,
                                                  &g_camera_picker_badges[i]);
        lv_obj_add_flag(g_camera_picker_rows[i], LV_OBJ_FLAG_HIDDEN);
    }
    g_camera_picker_note = make_label(g_camera_picker_panel, "", 20, 448, LBL_INFO);
    lv_obj_set_width(g_camera_picker_note, 648);
    lv_obj_set_style_text_font(g_camera_picker_note, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_camera_picker_note, LV_LABEL_LONG_MODE_DOTS);
    g_camera_picker_refresh = make_button(g_camera_picker_panel, "REFRESH", 20, 476, 190, 52,
                                          cam_pick_refresh_cb);
    g_camera_picker_prev = make_button(g_camera_picker_panel, "Prev", 222, 476, 130, 52,
                                       cam_pick_prev_cb);
    g_camera_picker_page = make_label(g_camera_picker_panel, "", 360, 492, LBL_TEXT);
    lv_obj_set_width(g_camera_picker_page, 120);
    lv_obj_set_style_text_align(g_camera_picker_page, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_set_style_text_font(g_camera_picker_page, &lv_font_montserrat_16, 0);
    g_camera_picker_next = make_button(g_camera_picker_panel, "Next", 490, 476, 150, 52,
                                       cam_pick_next_cb);
    lv_obj_add_flag(g_camera_picker_modal, LV_OBJ_FLAG_HIDDEN);

    /* 4) Explicit open confirmation with hardware auto-connect warning. */
    g_cam_confirm_modal = lv_obj_create(scr);
    lv_obj_remove_style_all(g_cam_confirm_modal);
    lv_obj_set_pos(g_cam_confirm_modal, 0, 0);
    lv_obj_set_size(g_cam_confirm_modal, SCREEN_W, SCREEN_H);
    lv_obj_set_style_bg_color(g_cam_confirm_modal, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_cam_confirm_modal, LV_OPA_COVER, 0);
    lv_obj_remove_flag(g_cam_confirm_modal, LV_OBJ_FLAG_SCROLLABLE);
    g_cam_confirm_panel = camera_make_panel(g_cam_confirm_modal, 150, 420);
    title = make_label(g_cam_confirm_panel, "Open camera?", 20, 16, LBL_ACCENT);
    lv_obj_set_style_text_font(title, &lv_font_montserrat_20, 0);
    g_cam_confirm_name = make_label(g_cam_confirm_panel, "--", 20, 60, LBL_TEXT);
    lv_obj_set_width(g_cam_confirm_name, 648);
    lv_obj_set_style_text_font(g_cam_confirm_name, &lv_font_montserrat_20, 0);
    lv_label_set_long_mode(g_cam_confirm_name, LV_LABEL_LONG_MODE_DOTS);
    g_cam_confirm_warn = make_label(g_cam_confirm_panel, "", 20, 106, LBL_INFO);
    lv_obj_set_width(g_cam_confirm_warn, 648);
    lv_obj_set_height(g_cam_confirm_warn, 170);
    lv_obj_set_style_text_font(g_cam_confirm_warn, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_cam_confirm_warn, LV_LABEL_LONG_MODE_WRAP);
    g_cam_confirm_cancel = make_button(g_cam_confirm_panel, "Cancel", 20, 320, 250, 58,
                                       cam_confirm_cancel_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_cam_confirm_cancel, 0),
                               &lv_font_montserrat_16, 0);
    g_cam_confirm_open = make_button(g_cam_confirm_panel, "Open camera", 300, 320, 368, 58,
                                     cam_confirm_open_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_cam_confirm_open, 0),
                               &lv_font_montserrat_16, 0);
    lv_obj_add_flag(g_cam_confirm_modal, LV_OBJ_FLAG_HIDDEN);

    /* 5) STARTING HARDWARE / OPEN_UNCONFIRMED startup panel. */
    g_startup_modal = lv_obj_create(scr);
    lv_obj_remove_style_all(g_startup_modal);
    lv_obj_set_pos(g_startup_modal, 0, 0);
    lv_obj_set_size(g_startup_modal, SCREEN_W, SCREEN_H);
    lv_obj_set_style_bg_color(g_startup_modal, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_startup_modal, LV_OPA_COVER, 0);
    lv_obj_remove_flag(g_startup_modal, LV_OBJ_FLAG_SCROLLABLE);
    g_startup_panel = camera_make_panel(g_startup_modal, 90, 520);
    g_startup_title = make_label(g_startup_panel, "STARTING HARDWARE", 20, 16, LBL_ACCENT);
    lv_obj_set_style_text_font(g_startup_title, &lv_font_montserrat_20, 0);
    g_startup_name = make_label(g_startup_panel, "--", 20, 58, LBL_TEXT);
    lv_obj_set_width(g_startup_name, 648);
    lv_obj_set_style_text_font(g_startup_name, &lv_font_montserrat_16, 0);
    lv_label_set_long_mode(g_startup_name, LV_LABEL_LONG_MODE_DOTS);
    static const char *const startup_names[3] = {"Camera", "Mount", "Preview"};
    lv_obj_t *vals[3] = {NULL, NULL, NULL};
    for (int i = 0; i < 3; i++) {
        lv_obj_t *name_lbl = make_label(g_startup_panel, startup_names[i], 20,
                                        104 + i * 40, LBL_DIM);
        lv_obj_set_width(name_lbl, 150);
        lv_obj_set_style_text_font(name_lbl, &lv_font_montserrat_16, 0);
        vals[i] = make_label(g_startup_panel, "--", 190, 104 + i * 40, LBL_INFO);
        lv_obj_set_width(vals[i], 470);
        lv_obj_set_style_text_font(vals[i], &lv_font_montserrat_16, 0);
        lv_label_set_long_mode(vals[i], LV_LABEL_LONG_MODE_DOTS);
    }
    g_startup_cam_val = vals[0];
    g_startup_mount_val = vals[1];
    g_startup_preview_val = vals[2];
    g_startup_note = make_label(g_startup_panel, "", 20, 238, LBL_DIM);
    lv_obj_set_width(g_startup_note, 648);
    lv_obj_set_height(g_startup_note, 116);
    lv_obj_set_style_text_font(g_startup_note, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_startup_note, LV_LABEL_LONG_MODE_WRAP);
    g_startup_retry = make_button(g_startup_panel, "Retry", 20, 384, 260, 58,
                                  startup_retry_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_startup_retry, 0),
                               &lv_font_montserrat_16, 0);
    g_startup_close = make_button(g_startup_panel, "Cancel", 308, 384, 340, 58,
                                  startup_close_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_startup_close, 0),
                               &lv_font_montserrat_16, 0);
    lv_obj_add_flag(g_startup_modal, LV_OBJ_FLAG_HIDDEN);
}

static bool camera_showable_host(const finder_diag_report_t *rep, bool paired)
{
    if (!paired || rep == NULL || !rep->host_fresh) {
        return false;
    }
    return rep->layers[FINDER_DIAG_LAYER_GATEWAY].state == FINDER_DIAG_ST_READY &&
           rep->layers[FINDER_DIAG_LAYER_ADAPTER].state == FINDER_DIAG_ST_READY;
}

static const char *camera_phase_status_text(const camera_ui_view_t *v)
{
    switch (v->phase) {
    case FINDER_CAM_PHASE_LIST_LOADING: return "Loading camera list...";
    case FINDER_CAM_PHASE_LIST_READY: return "Select a camera";
    case FINDER_CAM_PHASE_OPEN_CONFIRM: return "Confirm camera open";
    case FINDER_CAM_PHASE_OPEN_PENDING: return "Opening camera...";
    case FINDER_CAM_PHASE_OPEN_UNCONFIRMED:
        return "Unconfirmed: checking actual camera state";
    case FINDER_CAM_PHASE_CAMERA_SELECTED: return "Selected; verifying actual camera";
    case FINDER_CAM_PHASE_WAITING_FOR_FRAME: return "Camera open; waiting for preview frame";
    case FINDER_CAM_PHASE_READY: return "Connected / ready";
    case FINDER_CAM_PHASE_ERROR: return v->note[0] ? v->note : "Camera error";
    case FINDER_CAM_PHASE_NO_CAMERA:
    default: return "No selected camera";
    }
}

static void refresh_camera_ui(const app_state_t *snap, bool paired,
                              const finder_diag_report_t *rep)
{
    if (g_cam_pick_panel == NULL || g_camera_modal == NULL) {
        return;
    }
    camera_ui_view_t v;
    camera_copy_ui_view(&v);
    const theme_palette_t *c = pal();
    bool host_ready = camera_showable_host(rep, paired);
    bool open_flow = v.phase == FINDER_CAM_PHASE_OPEN_CONFIRM ||
                     v.phase == FINDER_CAM_PHASE_OPEN_PENDING ||
                     v.phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED ||
                     v.phase == FINDER_CAM_PHASE_CAMERA_SELECTED ||
                     v.phase == FINDER_CAM_PHASE_WAITING_FOR_FRAME;
    bool allow_select = !open_flow &&
                        (v.phase == FINDER_CAM_PHASE_NO_CAMERA ||
                         v.phase == FINDER_CAM_PHASE_LIST_READY ||
                         v.phase == FINDER_CAM_PHASE_READY ||
                         v.phase == FINDER_CAM_PHASE_ERROR);
    if (v.phase == FINDER_CAM_PHASE_ERROR && v.target_valid) {
        allow_select = false;
    }

    /* Startup modal visibility: set by explicit confirmation; hidden once
     * real state returns to READY / no camera / list. */
    if (s_startup_ui_visible &&
        (v.phase == FINDER_CAM_PHASE_READY ||
         v.phase == FINDER_CAM_PHASE_NO_CAMERA ||
         v.phase == FINDER_CAM_PHASE_LIST_READY)) {
        s_startup_ui_visible = false;
#if FINDER_SIM_STOP_ENABLED
        stop_page_generation_bump();
#endif
    }
    if (!s_startup_ui_visible && g_startup_modal != NULL) {
        lv_obj_add_flag(g_startup_modal, LV_OBJ_FLAG_HIDDEN);
    }

    /* No-camera SELECT CAMERA panel: only when host is truly ready and no
     * usable camera is selected; disabled/fake empty list never shown while
     * adapter diagnostics are unavailable. */
    bool show_overlay = host_ready &&
        (v.phase == FINDER_CAM_PHASE_NO_CAMERA ||
         v.phase == FINDER_CAM_PHASE_LIST_LOADING ||
         v.phase == FINDER_CAM_PHASE_LIST_READY) &&
        !s_startup_ui_visible;
    if (v.phase == FINDER_CAM_PHASE_READY) {
        show_overlay = false;
    }
    s_camera_overlay_visible = show_overlay;
    if (show_overlay) {
        if (lv_obj_has_flag(g_cam_pick_panel, LV_OBJ_FLAG_HIDDEN)) {
            lv_obj_remove_flag(g_cam_pick_panel, LV_OBJ_FLAG_HIDDEN);
            lv_obj_move_foreground(g_cam_pick_panel);
        }
    } else {
        lv_obj_add_flag(g_cam_pick_panel, LV_OBJ_FLAG_HIDDEN);
    }

    static char pick_name_cache[FINDER_CAMERA_PAGE_SIZE][FINDER_CAMERA_NAME_MAX + 24];
    static char pick_badge_cache[FINDER_CAMERA_PAGE_SIZE][48];
    static char picker_name_cache[FINDER_CAMERA_PAGE_SIZE][FINDER_CAMERA_NAME_MAX + 24];
    static char picker_badge_cache[FINDER_CAMERA_PAGE_SIZE][48];
    camera_update_rows(g_cam_pick_rows, g_cam_pick_badges,
                       pick_name_cache, pick_badge_cache, &v, allow_select);
    camera_update_rows(g_camera_picker_rows, g_camera_picker_badges,
                       picker_name_cache, picker_badge_cache, &v, allow_select);

    char text[160];
    char page_text[32];
    if (v.page_count > 0) {
        snprintf(page_text, sizeof(page_text), "%d / %d", s_camera_page + 1, v.page_count);
    } else {
        snprintf(page_text, sizeof(page_text), "0 / 0");
    }
    static char pick_page_cache[32], picker_page_cache[32];
    ui_set_label_cached(g_cam_pick_page, pick_page_cache, sizeof(pick_page_cache), page_text);
    ui_set_label_cached(g_camera_picker_page, picker_page_cache, sizeof(picker_page_cache),
                        page_text);
    if (v.list_loading) {
        snprintf(text, sizeof(text), "Loading camera list...");
    } else if (v.list_error[0] != '\0' && !v.list_available) {
        snprintf(text, sizeof(text), "%.110s", v.list_error);
    } else if (v.count == 0) {
        snprintf(text, sizeof(text), "No cameras reported by SharpCap");
    } else if (v.list_truncated) {
        snprintf(text, sizeof(text), "%d cameras; showing first %d", v.total_count, v.count);
    } else {
        snprintf(text, sizeof(text), "%d camera%s", v.count, v.count == 1 ? "" : "s");
    }
    static char pick_note_cache[160], picker_note_cache[160];
    ui_set_label_cached(g_cam_pick_note, pick_note_cache, sizeof(pick_note_cache), text);
    ui_set_label_cached(g_camera_picker_note, picker_note_cache,
                        sizeof(picker_note_cache), text);

    /* Page / refresh buttons. */
    bool prev_enabled = allow_select && s_camera_page > 0;
    bool next_enabled = allow_select && s_camera_page + 1 < v.page_count;
    bool refresh_enabled = paired && !open_flow && !v.list_loading;
    lv_obj_t *prev_btns[2] = {g_cam_pick_prev, g_camera_picker_prev};
    lv_obj_t *next_btns[2] = {g_cam_pick_next, g_camera_picker_next};
    lv_obj_t *ref_btns[2] = {g_cam_pick_refresh, g_camera_picker_refresh};
    for (int i = 0; i < 2; i++) {
        if (prev_btns[i] != NULL) {
            if (prev_enabled) lv_obj_remove_state(prev_btns[i], LV_STATE_DISABLED);
            else lv_obj_add_state(prev_btns[i], LV_STATE_DISABLED);
        }
        if (next_btns[i] != NULL) {
            if (next_enabled) lv_obj_remove_state(next_btns[i], LV_STATE_DISABLED);
            else lv_obj_add_state(next_btns[i], LV_STATE_DISABLED);
        }
        if (ref_btns[i] != NULL) {
            if (refresh_enabled) lv_obj_remove_state(ref_btns[i], LV_STATE_DISABLED);
            else lv_obj_add_state(ref_btns[i], LV_STATE_DISABLED);
        }
    }

    /* Settings -> Camera page text and controls. */
    if (snap != NULL) {
        if (snap->camera_ok && snap->camera_actual_known &&
            snap->camera_actual_name[0] != '\0') {
            snprintf(text, sizeof(text), "Current: %.90s", snap->camera_actual_name);
        } else if (v.target_valid && v.target_name[0] != '\0') {
            snprintf(text, sizeof(text), "Requested: %.90s", v.target_name);
        } else {
            snprintf(text, sizeof(text), "Current: none");
        }
        static char cur_cache[160], st_cache[160], last_cache[160], sst_cache[160];
        ui_set_label_cached(g_camera_page_current, cur_cache, sizeof(cur_cache), text);
        snprintf(text, sizeof(text), "Status: %s", camera_phase_status_text(&v));
        ui_set_label_cached(g_camera_page_status, st_cache, sizeof(st_cache), text);
        lv_obj_set_style_text_color(g_camera_page_status,
            lv_color_hex(v.phase == FINDER_CAM_PHASE_READY ? c->ok
                          : (v.phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED ||
                             v.phase == FINDER_CAM_PHASE_ERROR) ? c->bad : c->info), 0);
        snprintf(text, sizeof(text), "Last used: %.90s",
                 v.pref_valid ? v.pref_name : "none");
        ui_set_label_cached(g_camera_page_last, last_cache, sizeof(last_cache), text);
        if (g_startup_modal != NULL) {
            const char *title = "STARTING HARDWARE";
            if (v.phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED) {
                title = "CAMERA OPEN UNCONFIRMED";
            } else if (v.phase == FINDER_CAM_PHASE_ERROR) {
                title = "CAMERA OPEN FAILED";
            }
            static char stitle_cache[40];
            ui_set_label_cached(g_startup_title, stitle_cache, sizeof(stitle_cache), title);
            const char *name = v.target_valid && v.target_name[0] != '\0'
                                   ? v.target_name
                                   : (snap->camera_actual_known
                                          ? snap->camera_actual_name : "--");
            static char sname_cache[FINDER_CAMERA_NAME_MAX + 8];
            ui_set_label_cached(g_startup_name, sname_cache, sizeof(sname_cache), name);
            const char *cam_val = "Checking";
            if (v.phase == FINDER_CAM_PHASE_OPEN_PENDING) {
                cam_val = "Opening";
            } else if (v.phase == FINDER_CAM_PHASE_CAMERA_SELECTED) {
                cam_val = "Opening (verifying)";
            } else if (v.phase == FINDER_CAM_PHASE_WAITING_FOR_FRAME) {
                cam_val = "Open (waiting preview)";
            } else if (v.phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED) {
                cam_val = "Unconfirmed (timeout)";
            } else if (v.phase == FINDER_CAM_PHASE_ERROR) {
                cam_val = "Not confirmed";
            } else if (v.phase == FINDER_CAM_PHASE_READY) {
                cam_val = snap->camera_actual_known ? snap->camera_actual_name : "Ready";
            } else if (v.phase == FINDER_CAM_PHASE_OPEN_CONFIRM) {
                cam_val = "Waiting for confirmation";
            }
            static char scam_cache[FINDER_CAMERA_NAME_MAX + 32];
            ui_set_label_cached(g_startup_cam_val, scam_cache, sizeof(scam_cache), cam_val);
            const char *mount_text = finder_camera_mount_state_text(
                (finder_mount_state_t)snap->mount_state);
            static char smount_cache[32];
            ui_set_label_cached(g_startup_mount_val, smount_cache, sizeof(smount_cache),
                                mount_text);
            const char *preview_val = "Waiting";
            if (v.phase == FINDER_CAM_PHASE_READY) {
                preview_val = "Ready";
            } else if (v.phase == FINDER_CAM_PHASE_WAITING_FOR_FRAME) {
                preview_val = "Waiting for new frame";
            } else if (v.phase == FINDER_CAM_PHASE_ERROR) {
                preview_val = "Not started";
            }
            static char spv_cache[64];
            ui_set_label_cached(g_startup_preview_val, spv_cache, sizeof(spv_cache),
                                preview_val);
            const char *note = v.note[0] ? v.note : "";
            if (note[0] == '\0') {
                if (v.phase == FINDER_CAM_PHASE_OPEN_CONFIRM) {
                    note = "Waiting for confirmation.";
                } else if (v.phase == FINDER_CAM_PHASE_OPEN_PENDING ||
                           v.phase == FINDER_CAM_PHASE_CAMERA_SELECTED) {
                    note = "SharpCap is opening the selected camera and may load drivers or "
                           "connect preconfigured hardware. Please wait; do not tap repeatedly.";
                } else if (v.phase == FINDER_CAM_PHASE_WAITING_FOR_FRAME) {
                    note = "Camera is open; waiting for the first new preview frame.";
                }
            }
            static char snote_cache[FINDER_CAMERA_NOTE_MAX + 4];
            ui_set_label_cached(g_startup_note, snote_cache, sizeof(snote_cache), note);
            bool in_flight = v.phase == FINDER_CAM_PHASE_OPEN_PENDING ||
                             v.phase == FINDER_CAM_PHASE_CAMERA_SELECTED;
            bool retry_visible = v.phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED ||
                                 v.phase == FINDER_CAM_PHASE_WAITING_FOR_FRAME ||
                                 (v.phase == FINDER_CAM_PHASE_ERROR && v.target_valid);
            bool retry_enabled = paired && !in_flight;
            if (g_startup_retry != NULL) {
                const char *rlabel = v.phase == FINDER_CAM_PHASE_WAITING_FOR_FRAME
                                         ? "Retry preview" : "Retry";
                static char sretry_cache[24];
                lv_obj_t *rl = lv_obj_get_child(g_startup_retry, 0);
                if (rl != NULL) {
                    ui_set_label_cached(rl, sretry_cache, sizeof(sretry_cache), rlabel);
                }
                if (retry_visible) lv_obj_remove_flag(g_startup_retry, LV_OBJ_FLAG_HIDDEN);
                else lv_obj_add_flag(g_startup_retry, LV_OBJ_FLAG_HIDDEN);
                if (retry_enabled) lv_obj_remove_state(g_startup_retry, LV_STATE_DISABLED);
                else lv_obj_add_state(g_startup_retry, LV_STATE_DISABLED);
            }
            if (g_startup_close != NULL) {
                const char *clabel = in_flight ? "Please wait"
                    : ((v.phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED ||
                        (v.phase == FINDER_CAM_PHASE_ERROR && v.target_valid))
                           ? "Cancel" : "Close");
                static char sclose_cache[24];
                lv_obj_t *cl = lv_obj_get_child(g_startup_close, 0);
                if (cl != NULL) {
                    ui_set_label_cached(cl, sclose_cache, sizeof(sclose_cache), clabel);
                }
                if (in_flight) lv_obj_add_state(g_startup_close, LV_STATE_DISABLED);
                else lv_obj_remove_state(g_startup_close, LV_STATE_DISABLED);
            }
            if (s_startup_ui_visible) {
                if (lv_obj_has_flag(g_startup_modal, LV_OBJ_FLAG_HIDDEN)) {
                    lv_obj_remove_flag(g_startup_modal, LV_OBJ_FLAG_HIDDEN);
                }
                lv_obj_move_foreground(g_startup_modal);
            }
        }
        /* Settings -> Camera buttons. */
        bool change_enabled = host_ready && allow_select;
        if (g_camera_page_change != NULL) {
            if (change_enabled) lv_obj_remove_state(g_camera_page_change, LV_STATE_DISABLED);
            else lv_obj_add_state(g_camera_page_change, LV_STATE_DISABLED);
        }
        if (g_camera_page_refresh != NULL) {
            if (paired && !open_flow && !v.list_loading) {
                lv_obj_remove_state(g_camera_page_refresh, LV_STATE_DISABLED);
            } else {
                lv_obj_add_state(g_camera_page_refresh, LV_STATE_DISABLED);
            }
        }
        (void)cur_cache; (void)st_cache; (void)last_cache; (void)sst_cache;
        (void)camera_phase_status_text;
    }
}


/* ---------- Phase 08: target lock UI, detail popup and hit metadata ---------- */

typedef struct {
    bool active;
    finder_lock_status_t status;
    bool trusted_offset;
    bool have_offset;
    float offset_arcmin;
    bool pixel_ok;
    bool in_frame;
    float target_px, target_py;
    char id[FINDER_LOCK_ID_MAX];
    char name[FINDER_LOCK_NAME_MAX];
    char type[FINDER_LOCK_TYPE_MAX];
    bool have_mag;
    float mag;
    int64_t solve_age_ms;
    char summary[160];
} lock_view_t;

typedef struct {
    bool marker_visible;
    bool label_visible;
    float marker_sx, marker_sy;
    int label_sx, label_sy, label_w, label_h;
} lock_geom_t;

static lock_geom_t g_lock_geom;
static lock_view_t g_lock_view_cache;

static void lock_view_from_snap(const app_state_t *snap,
                                const finder_prefs_t *prefs, bool paired,
                                lock_view_t *out)
{
    memset(out, 0, sizeof(*out));
    if (snap == NULL || !snap->lock.active) {
        return;
    }
    const target_lock_t *lk = &snap->lock;
    out->active = true;
    snprintf(out->id, sizeof(out->id), "%s", lk->id);
    snprintf(out->name, sizeof(out->name), "%s", lk->name[0] != '\0' ? lk->name : lk->id);
    snprintf(out->type, sizeof(out->type), "%s", lk->type);
    out->have_mag = isfinite(lk->mag) && lk->mag > -90.0f;
    out->mag = lk->mag;
    out->solve_age_ms = -1;

    bool response_current = lk->have_response && lk->response_seq == lk->seq &&
                            strcasecmp(lk->id, lk->target_id) == 0;
    const char *validity = lock_validity_name(snap);
    bool solution_ok = response_current && lk->solution_id[0] != '\0' &&
                       snap->solution_id[0] != '\0' &&
                       strcmp(lk->solution_id, snap->solution_id) == 0 &&
                       !snap->solving && snap->validity_seen &&
                       snap->solution_state == SOLVE_VAL_FRESH;
    const char *active_id = snap->optics.active_id;
    const char *active_state = snap->optics.active_state[0] != '\0'
                                   ? snap->optics.active_state : "unavailable";
    bool axis_known = strcmp(active_state, "calibrated") == 0 &&
                      snap->optics.active_point_valid;
    if (strcmp(active_state, "calibrated") == 0 && !snap->optics.active_point_valid) {
        active_state = "unavailable";
    }
    int cur_w = 0, cur_h = 0;
    if (snap->cam_w > 0 && snap->cam_h > 0) {
        cur_w = snap->cam_w;
        cur_h = snap->cam_h;
    } else {
        cur_w = snap->optics.current_w;
        cur_h = snap->optics.current_h;
    }
    bool frame_ok = cur_w > 0 && cur_h > 0 &&
                    lk->frame_w == cur_w && lk->frame_h == cur_h;
    bool axis_ok = axis_known
        ? (lk->axis_valid && fabsf(lk->axis_x - snap->optics.active_x) < 0.05f &&
           fabsf(lk->axis_y - snap->optics.active_y) < 0.05f)
        : !lk->axis_valid;
    bool profile_ok = response_current &&
                      strcmp(lk->profile_id, active_id) == 0 &&
                      strcmp(lk->calibration_status, active_state) == 0 &&
                      strcmp(lk->geometry_key, snap->optics.geometry_key) == 0 &&
                      frame_ok && axis_ok;
    bool host_pos = response_current && lk->host_position_valid;
    bool host_off = response_current && lk->host_have_offset;
    const char *host_status = response_current ? lk->host_status : "";
    out->status = finder_lock_effective(paired, validity, solution_ok, profile_ok,
                                        host_pos, host_off, host_status,
                                        lk->offset_arcmin);
    out->trusted_offset = (out->status == FINDER_LOCK_STATUS_OFFSET ||
                           out->status == FINDER_LOCK_STATUS_NEAR_CENTER) &&
                          response_current && solution_ok && profile_ok &&
                          lk->host_have_offset && isfinite(lk->offset_arcmin) &&
                          lk->offset_arcmin >= 0.0f;
    out->have_offset = out->trusted_offset;
    out->offset_arcmin = out->have_offset ? lk->offset_arcmin : 0.0f;
    out->in_frame = response_current && lk->in_frame;
    out->pixel_ok = response_current && solution_ok && profile_ok && host_pos &&
                    lk->target_pixel_valid && isfinite(lk->target_px) &&
                    isfinite(lk->target_py) &&
                    (out->status == FINDER_LOCK_STATUS_OFFSET ||
                     out->status == FINDER_LOCK_STATUS_NEAR_CENTER ||
                     out->status == FINDER_LOCK_STATUS_UNCALIBRATED);
    out->target_px = lk->target_px;
    out->target_py = lk->target_py;
    if (out->trusted_offset) {
        out->solve_age_ms = solution_age_ms(snap, esp_timer_get_time() / 1000);
    }
    finder_lock_format_summary(lk->id, out->status, out->offset_arcmin,
                               prefs != NULL ? prefs->reticle_mode : 0,
                               out->in_frame, out->summary, sizeof(out->summary));
}

static void lock_marker_hide(void)
{
    if (g_lock_circle != NULL) lv_obj_add_flag(g_lock_circle, LV_OBJ_FLAG_HIDDEN);
    for (int i = 0; i < 8; i++) {
        if (g_lock_arms[i] != NULL) lv_obj_add_flag(g_lock_arms[i], LV_OBJ_FLAG_HIDDEN);
    }
    if (g_lock_label != NULL) lv_obj_add_flag(g_lock_label, LV_OBJ_FLAG_HIDDEN);
    memset(&g_lock_geom, 0, sizeof(g_lock_geom));
}

static void lock_marker_place(int cx, int cy)
{
    const int half = FINDER_LOCK_BRACKET_HALF_PX;
    const int arm = FINDER_LOCK_BRACKET_ARM_PX;
    const int t = 2;
    const int circle = 36;
    if (g_lock_circle != NULL) {
        ret_place(g_lock_circle, cx - circle / 2, cy - circle / 2, circle, circle, true);
    }
    /* Four corner brackets: horizontal + vertical short lines, no fill and
     * no object over the target centre. */
    ret_place(g_lock_arms[0], cx - half, cy - half, arm, t, true);
    ret_place(g_lock_arms[1], cx - half, cy - half, t, arm, true);
    ret_place(g_lock_arms[2], cx + half - arm + 1, cy - half, arm, t, true);
    ret_place(g_lock_arms[3], cx + half - t + 1, cy - half, t, arm, true);
    ret_place(g_lock_arms[4], cx - half, cy + half - t + 1, arm, t, true);
    ret_place(g_lock_arms[5], cx - half, cy + half - arm + 1, t, arm, true);
    ret_place(g_lock_arms[6], cx + half - arm + 1, cy + half - t + 1, arm, t, true);
    ret_place(g_lock_arms[7], cx + half - t + 1, cy + half - arm + 1, t, arm, true);
}

static void set_button_text(lv_obj_t *btn, const char *text)
{
    if (btn == NULL) {
        return;
    }
    lv_obj_t *label = lv_obj_get_child(btn, 0);
    if (label != NULL) {
        lv_label_set_text(label, text != NULL ? text : "");
    }
}

static void set_obj_shown(lv_obj_t *obj, bool shown)
{
    if (obj == NULL) {
        return;
    }
    if (shown) {
        lv_obj_remove_flag(obj, LV_OBJ_FLAG_HIDDEN);
    } else {
        lv_obj_add_flag(obj, LV_OBJ_FLAG_HIDDEN);
    }
}

static void target_modal_hide_only(void)
{
    if (g_target_modal != NULL) {
        lv_obj_add_flag(g_target_modal, LV_OBJ_FLAG_HIDDEN);
    }
    g_target_modal_mode = TARGET_MODAL_NONE;
}

static void target_modal_close(void)
{
    target_modal_hide_only();
    g_preview_pause = g_params_open ||
                      (g_modal != NULL && !lv_obj_has_flag(g_modal, LV_OBJ_FLAG_HIDDEN)) ||
                      (g_overlay_modal != NULL &&
                       !lv_obj_has_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN)) ||
                      (g_alignment_modal != NULL &&
                       !lv_obj_has_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN)) ||
                      (g_view_modal != NULL &&
                       !lv_obj_has_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN)) ||
                      (g_param_modal != NULL &&
                       !lv_obj_has_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN)) ||
                      solve_assist_modal_visible();
    g_modal_open = modal_any_open();
    finder_tap_reset(&g_tap);
    g_last_activity_tick = lv_tick_get();
}

static void target_modal_open(target_modal_mode_t mode)
{
    g_target_modal_mode = mode;
    g_preview_pause = true;
    finder_tap_reset(&g_tap);
    g_modal_open = true;
    refresh_target_modal_ui();
    if (g_target_modal != NULL) {
        lv_obj_remove_flag(g_target_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_target_modal);
    }
    g_last_activity_tick = lv_tick_get();
}

static void target_modal_close_cb(lv_event_t *e)
{
    (void)e;
    target_modal_close();
}

static void target_primary_cb(lv_event_t *e)
{
    (void)e;
    if (g_target_modal_mode == TARGET_MODAL_INFO) {
        if (target_lock_set(g_popup_target.id, g_popup_target.name,
                            g_popup_target.type, g_popup_target.mag,
                            g_popup_target.have_mag)) {
            char msg[96];
            snprintf(msg, sizeof(msg), "Target locked: %.64s", g_popup_target.id);
            state_set_message(msg);
        }
        target_modal_close();
    } else if (g_target_modal_mode == TARGET_MODAL_DETAIL) {
        /* Keep current lock identity until the user confirms another target. */
        target_modal_close();
        state_set_message("Tap another target to change lock");
    }
}

static void target_secondary_cb(lv_event_t *e)
{
    (void)e;
    if (g_target_modal_mode == TARGET_MODAL_INFO) {
        target_modal_close();
    } else if (g_target_modal_mode == TARGET_MODAL_DETAIL) {
        target_lock_clear();
        target_modal_close();
        state_set_message("Target lock cleared");
    }
}

static void target_candidate_cb(lv_event_t *e)
{
    int idx = (int)(intptr_t)lv_obj_get_user_data(lv_event_get_target(e));
    if (idx < 0 || idx >= g_target_candidate_n) {
        return;
    }
    if (g_target_candidates[idx].locked) {
        g_target_modal_mode = TARGET_MODAL_DETAIL;
    } else {
        g_popup_target = g_target_candidates[idx];
        g_target_modal_mode = TARGET_MODAL_INFO;
    }
    refresh_target_modal_ui();
    if (g_target_modal != NULL) {
        lv_obj_move_foreground(g_target_modal);
    }
    g_last_activity_tick = lv_tick_get();
}

static void refresh_target_modal_ui(void)
{
    if (g_target_modal == NULL || g_target_panel == NULL ||
        g_target_modal_mode == TARGET_MODAL_NONE) {
        return;
    }
    static app_state_t snap;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    snap = s_state;
    xSemaphoreGive(s_state_lock);
    finder_prefs_t prefs;
    finder_prefs_get(&prefs);
    bool paired = usb_link_state() == LINK_STATE_PAIRED;
    lock_view_t lv;
    lock_view_from_snap(&snap, &prefs, paired, &lv);

    if (g_target_modal_mode == TARGET_MODAL_INFO) {
        const char *title = g_popup_target.name[0] != '\0' ? g_popup_target.name
                                                           : g_popup_target.id;
        lv_label_set_text(g_target_title, title);
        char info[128] = "";
        size_t off = 0;
        if (g_popup_target.type[0] != '\0') {
            off += (size_t)snprintf(info + off, sizeof(info) - off, "%s",
                                    g_popup_target.type);
        }
        if (g_popup_target.have_mag && off < sizeof(info)) {
            off += (size_t)snprintf(info + off, sizeof(info) - off, "%sMag %.1f",
                                    off > 0 ? " | " : "", (double)g_popup_target.mag);
        }
        lv_label_set_text(g_target_body, info);
        set_obj_shown(g_target_body, info[0] != '\0');
        set_button_text(g_target_btn_primary, "Lock");
        set_button_text(g_target_btn_secondary, "Cancel");
        set_obj_shown(g_target_btn_primary, true);
        set_obj_shown(g_target_btn_secondary, true);
        set_obj_shown(g_target_btn_close, false);
        set_obj_shown(g_target_cand_cancel, false);
        for (int i = 0; i < FINDER_LOCK_CANDIDATES_MAX; i++) {
            set_obj_shown(g_target_cand_btns[i], false);
        }
        return;
    }
    if (g_target_modal_mode == TARGET_MODAL_CANDIDATES) {
        lv_label_set_text(g_target_title, "Choose target");
        set_obj_shown(g_target_body, false);
        set_obj_shown(g_target_btn_primary, false);
        set_obj_shown(g_target_btn_secondary, false);
        set_obj_shown(g_target_btn_close, false);
        set_obj_shown(g_target_cand_cancel, true);
        for (int i = 0; i < FINDER_LOCK_CANDIDATES_MAX; i++) {
            if (i < g_target_candidate_n) {
                char text[128];
                const finder_hit_meta_t *m = &g_target_candidates[i];
                snprintf(text, sizeof(text), "%s%s%s",
                         m->name[0] != '\0' ? m->name : m->id,
                         m->type[0] != '\0' ? "  |  " : "", m->type);
                set_button_text(g_target_cand_btns[i], text);
                set_obj_shown(g_target_cand_btns[i], true);
            } else {
                set_obj_shown(g_target_cand_btns[i], false);
            }
        }
        return;
    }

    /* DETAIL: locked target identity + only fields supported by current
     * trusted context.  Stale/invalid position hides old offset/ring. */
    if (!lv.active) {
        target_modal_close();
        return;
    }
    lv_label_set_text(g_target_title, lv.name);
    char body[512];
    size_t off = 0;
    if (lv.type[0] != '\0') {
        off += (size_t)snprintf(body + off, sizeof(body) - off, "Type: %s\n", lv.type);
    }
    if (lv.have_mag && off < sizeof(body)) {
        off += (size_t)snprintf(body + off, sizeof(body) - off, "Mag: %.1f\n",
                                (double)lv.mag);
    }
    if (off < sizeof(body)) {
        if (lv.status == FINDER_LOCK_STATUS_OFFSET ||
            lv.status == FINDER_LOCK_STATUS_NEAR_CENTER) {
            char off_txt[48];
            finder_lock_format_offset(lv.offset_arcmin, off_txt, sizeof(off_txt));
            off += (size_t)snprintf(body + off, sizeof(body) - off, "%s\n", off_txt);
            if (lv.status == FINDER_LOCK_STATUS_NEAR_CENTER) {
                off += (size_t)snprintf(body + off, sizeof(body) - off,
                                        "Status: Near center\n");
            }
            char ring[64];
            finder_lock_format_ring(prefs.reticle_mode, lv.offset_arcmin,
                                    ring, sizeof(ring));
            if (ring[0] != '\0') {
                off += (size_t)snprintf(body + off, sizeof(body) - off,
                                        "Ring: %s\n", ring);
            }
            if (!lv.in_frame) {
                off += (size_t)snprintf(body + off, sizeof(body) - off,
                                        "Outside finder\n");
            }
            if (lv.solve_age_ms >= 0) {
                char age[16];
                format_age_short((double)lv.solve_age_ms / 1000.0, age, sizeof(age));
                off += (size_t)snprintf(body + off, sizeof(body) - off,
                                        "Solve age: %s\n", age);
            }
        } else if (lv.status == FINDER_LOCK_STATUS_UNCALIBRATED) {
            off += (size_t)snprintf(body + off, sizeof(body) - off,
                                    "Status: Uncalibrated\n");
            if (!lv.in_frame) {
                off += (size_t)snprintf(body + off, sizeof(body) - off,
                                        "Outside finder\n");
            }
        } else if (lv.status == FINDER_LOCK_STATUS_SOLVE_REQUIRED) {
            off += (size_t)snprintf(body + off, sizeof(body) - off,
                                    "Status: Solve required\n");
        } else {
            off += (size_t)snprintf(body + off, sizeof(body) - off,
                                    "Status: Position uncertain\n");
        }
    }
    /* Trim trailing newline. */
    if (off > 0 && body[off - 1] == '\n') {
        body[off - 1] = '\0';
    }
    lv_label_set_text(g_target_body, body);
    set_obj_shown(g_target_body, body[0] != '\0');
    set_button_text(g_target_btn_primary, "Change target");
    set_button_text(g_target_btn_secondary, "Clear target");
    set_button_text(g_target_btn_close, "Close");
    set_obj_shown(g_target_btn_primary, true);
    set_obj_shown(g_target_btn_secondary, true);
    set_obj_shown(g_target_btn_close, true);
    set_obj_shown(g_target_cand_cancel, false);
    for (int i = 0; i < FINDER_LOCK_CANDIDATES_MAX; i++) {
        set_obj_shown(g_target_cand_btns[i], false);
    }
}

static void build_target_modal(lv_obj_t *scr)
{
    const theme_palette_t *p = pal();
    g_target_modal = lv_obj_create(scr);
    lv_obj_remove_style_all(g_target_modal);
    lv_obj_set_pos(g_target_modal, 0, 0);
    lv_obj_set_size(g_target_modal, SCREEN_W, SCREEN_H);
    lv_obj_set_style_bg_color(g_target_modal, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_target_modal, LV_OPA_COVER, 0);
    lv_obj_remove_flag(g_target_modal, LV_OBJ_FLAG_SCROLLABLE);

    g_target_panel = lv_obj_create(g_target_modal);
    lv_obj_remove_style_all(g_target_panel);
    lv_obj_set_pos(g_target_panel, 40, 140);
    lv_obj_set_size(g_target_panel, 640, 430);
    lv_obj_set_style_bg_color(g_target_panel, lv_color_hex(p->panel), 0);
    lv_obj_set_style_bg_opa(g_target_panel, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(g_target_panel, 2, 0);
    lv_obj_set_style_border_color(g_target_panel, lv_color_hex(p->border), 0);
    lv_obj_set_style_radius(g_target_panel, 14, 0);
    lv_obj_remove_flag(g_target_panel, LV_OBJ_FLAG_SCROLLABLE);

    g_target_title = make_label(g_target_panel, "Target", 24, 18, LBL_ACCENT);
    lv_obj_set_pos(g_target_title, 24, 18);
    lv_obj_set_size(g_target_title, 592, 38);
    lv_obj_set_style_text_font(g_target_title, &lv_font_montserrat_20, 0);
    lv_label_set_long_mode(g_target_title, LV_LABEL_LONG_MODE_DOTS);

    g_target_body = make_label(g_target_panel, "", 24, 70, LBL_TEXT);
    lv_obj_set_pos(g_target_body, 24, 70);
    lv_obj_set_size(g_target_body, 592, 246);
    lv_obj_set_style_text_font(g_target_body, &lv_font_montserrat_16, 0);
    lv_label_set_long_mode(g_target_body, LV_LABEL_LONG_MODE_WRAP);

    g_target_btn_primary = make_button(g_target_panel, "Lock", 20, 338, 185, 62,
                                       target_primary_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_target_btn_primary, 0),
                               &lv_font_montserrat_16, 0);
    g_target_btn_secondary = make_button(g_target_panel, "Cancel", 217, 338, 185, 62,
                                         target_secondary_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_target_btn_secondary, 0),
                               &lv_font_montserrat_16, 0);
    g_target_btn_close = make_button(g_target_panel, "Close", 414, 338, 206, 62,
                                     target_modal_close_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_target_btn_close, 0),
                               &lv_font_montserrat_16, 0);

    for (int i = 0; i < FINDER_LOCK_CANDIDATES_MAX; i++) {
        g_target_cand_btns[i] = make_button(g_target_panel, "-", 20, 64 + i * 62,
                                            600, 52, target_candidate_cb);
        lv_obj_set_user_data(g_target_cand_btns[i], (void *)(intptr_t)i);
        lv_obj_t *lbl = lv_obj_get_child(g_target_cand_btns[i], 0);
        lv_obj_set_style_text_font(lbl, &lv_font_montserrat_14, 0);
        lv_obj_set_width(lbl, 576);
        lv_label_set_long_mode(lbl, LV_LABEL_LONG_MODE_DOTS);
        set_obj_shown(g_target_cand_btns[i], false);
    }
    g_target_cand_cancel = make_button(g_target_panel, "Cancel", 210, 338, 220, 60,
                                       target_modal_close_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_target_cand_cancel, 0),
                               &lv_font_montserrat_16, 0);
    set_obj_shown(g_target_cand_cancel, false);

    lv_obj_add_flag(g_target_modal, LV_OBJ_FLAG_HIDDEN);
}


/* ---------- Phase 09: Solve Assist modal and controls --------------------- */

static const char *const k_assist_preset_labels[FINDER_ASSIST_PRESET_COUNT] = {
    "0.5s", "1s", "2s", "3s", "5s"
};

static bool solve_assist_modal_visible(void)
{
    return g_assist_modal != NULL &&
           !lv_obj_has_flag(g_assist_modal, LV_OBJ_FLAG_HIDDEN);
}

static void solve_assist_modal_hide_only(void)
{
    if (g_assist_modal != NULL) {
        lv_obj_add_flag(g_assist_modal, LV_OBJ_FLAG_HIDDEN);
    }
}

static void solve_assist_close(void)
{
    solve_assist_modal_hide_only();
    g_preview_pause = g_params_open ||
                      (g_modal != NULL && !lv_obj_has_flag(g_modal, LV_OBJ_FLAG_HIDDEN)) ||
                      (g_overlay_modal != NULL &&
                       !lv_obj_has_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN)) ||
                      (g_alignment_modal != NULL &&
                       !lv_obj_has_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN)) ||
                      (g_view_modal != NULL &&
                       !lv_obj_has_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN)) ||
                      (g_target_modal != NULL &&
                       !lv_obj_has_flag(g_target_modal, LV_OBJ_FLAG_HIDDEN)) ||
                      (g_param_modal != NULL &&
                       !lv_obj_has_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN));
    g_modal_open = modal_any_open();
    finder_tap_reset(&g_tap);
    g_last_activity_tick = lv_tick_get();
}

static void solve_assist_open(void)
{
    if (g_calibrating) {
        return;
    }
    if (g_modal != NULL) lv_obj_add_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_overlay_modal != NULL) lv_obj_add_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_alignment_modal != NULL) lv_obj_add_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_view_modal != NULL) lv_obj_add_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN);
    if (g_param_modal != NULL) lv_obj_add_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);
    target_modal_hide_only();
    g_params_open = false;
    g_align_reset_armed = false;
    finder_prefs_t prefs;
    finder_prefs_get(&prefs);
    if (prefs.solve_assist_preset > FINDER_PREFS_ASSIST_PRESET_MAX) {
        g_assist_selected_idx = FINDER_PREFS_DEFAULT_ASSIST_PRESET;
    } else {
        g_assist_selected_idx = prefs.solve_assist_preset;
    }
    g_preview_pause = true;
    g_modal_open = true;
    finder_tap_reset(&g_tap);
    refresh_solve_assist_modal_ui();
    if (g_assist_modal != NULL) {
        lv_obj_remove_flag(g_assist_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_assist_modal);
    }
    send_ui_cmd(CMD_SOLVE_ASSIST_OPEN, 0);
    g_last_activity_tick = lv_tick_get();
}

static void assist_preset_cb(lv_event_t *e)
{
    uint8_t idx = (uint8_t)(intptr_t)lv_obj_get_user_data(lv_event_get_target(e));
    if (idx >= FINDER_ASSIST_PRESET_COUNT) {
        return;
    }
    bool active;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    active = s_state.assist_active;
    xSemaphoreGive(s_state_lock);
    if (active) {
        return;
    }
    g_assist_selected_idx = idx;
    refresh_solve_assist_modal_ui();
    g_last_activity_tick = lv_tick_get();
}

static void assist_start_cb(lv_event_t *e)
{
    (void)e;
    bool active;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    active = s_state.assist_active;
    xSemaphoreGive(s_state_lock);
    if (active) {
        return;
    }
    send_ui_cmd(CMD_SOLVE_ASSIST_START, g_assist_selected_idx);
    g_last_activity_tick = lv_tick_get();
}

static void assist_cancel_cb(lv_event_t *e)
{
    (void)e;
    bool active = false;
    bool cancelling = false;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    active = s_state.assist_active;
    cancelling = s_state.assist_cancelling;
    xSemaphoreGive(s_state_lock);
    if (active) {
        if (!cancelling) {
            send_ui_cmd(CMD_SOLVE_ASSIST_CANCEL, 0);
        }
        g_last_activity_tick = lv_tick_get();
        return;
    }
    solve_assist_close();
}

static void refresh_solve_assist_modal_ui(void)
{
    if (!solve_assist_modal_visible() || g_assist_panel == NULL) {
        return;
    }
    static app_state_t snap;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    snap = s_state;
    xSemaphoreGive(s_state_lock);
    const theme_palette_t *p = pal();
    bool active = snap.assist_active;
    bool seen = snap.assist_presets_seen;
    uint16_t mask = snap.assist_presets_mask;
    if (seen && mask != 0u && !(mask & (1u << g_assist_selected_idx))) {
        int wanted = FINDER_PREFS_DEFAULT_ASSIST_PRESET;
        finder_prefs_t prefs;
        finder_prefs_get(&prefs);
        if (prefs.solve_assist_preset <= FINDER_PREFS_ASSIST_PRESET_MAX &&
            (mask & (1u << prefs.solve_assist_preset))) {
            wanted = prefs.solve_assist_preset;
        }
        if (!(mask & (1u << wanted))) {
            for (int i = 0; i < FINDER_ASSIST_PRESET_COUNT; i++) {
                if (mask & (1u << i)) {
                    wanted = i;
                    break;
                }
            }
        }
        g_assist_selected_idx = (uint8_t)wanted;
    }
    static char line[96];
    if (snap.assist_have_current) {
        snprintf(line, sizeof(line), "Current exposure   %u ms",
                 (unsigned)snap.assist_current_ms);
    } else {
        snprintf(line, sizeof(line), "Current exposure   --");
    }
    lv_label_set_text(g_assist_current_label, line);

    static char status[128];
    if (active) {
        if (snap.assist_cancelling) {
            snprintf(status, sizeof(status), "Cancelling / Waiting for solve...");
        } else if (snap.assist_message[0] != '\0') {
            snprintf(status, sizeof(status), "%s", snap.assist_message);
        } else {
            snprintf(status, sizeof(status), "%s",
                     snap.assist_state[0] != '\0' ? snap.assist_state : "Working...");
        }
    } else if (snap.assist_outcome[0] != '\0' &&
               strcmp(snap.assist_state, "IDLE") != 0) {
        snprintf(status, sizeof(status), "%s", snap.assist_outcome);
    } else if (snap.assist_ready) {
        snprintf(status, sizeof(status), "Ready");
    } else if (snap.assist_message[0] != '\0') {
        snprintf(status, sizeof(status), "%s", snap.assist_message);
    } else if (snap.assist_unavailable[0] != '\0') {
        snprintf(status, sizeof(status), "Unavailable: %s", snap.assist_unavailable);
    } else {
        snprintf(status, sizeof(status), "Checking camera...");
    }
    lv_label_set_text(g_assist_status_label, status);
    uint32_t status_color = p->info;
    if (snap.assist_restore_unconfirmed) {
        status_color = p->bad;
    } else if (active) {
        status_color = p->accent;
    } else if (snap.assist_solve_success &&
               strcmp(snap.assist_state, "COMPLETED") == 0) {
        status_color = p->ok;
    } else if (strcmp(snap.assist_state, "FAILED") == 0 ||
               strcmp(snap.assist_state, "CANCELLED") == 0 ||
               strcmp(snap.assist_state, "RESTORE_UNCONFIRMED") == 0) {
        status_color = p->bad;
    }
    lv_obj_set_style_text_color(g_assist_status_label, lv_color_hex(status_color), 0);

    static char detail[160];
    if (snap.assist_restore_unconfirmed) {
        snprintf(detail, sizeof(detail),
                 "High priority: exposure restore unconfirmed. Check SharpCap before continuing.");
    } else if (!active && snap.assist_error_message[0] != '\0' &&
               strcmp(snap.assist_error_message, status) != 0) {
        snprintf(detail, sizeof(detail), "%s", snap.assist_error_message);
    } else if (!seen && !active && !snap.assist_have_current) {
        snprintf(detail, sizeof(detail), "Gain unchanged  |  only Exposure is adjusted");
    } else {
        snprintf(detail, sizeof(detail),
                 "Selected: %s  |  Gain unchanged  |  only Exposure is adjusted",
                 k_assist_preset_labels[g_assist_selected_idx < FINDER_ASSIST_PRESET_COUNT
                                        ? g_assist_selected_idx : 0]);
    }
    lv_label_set_text(g_assist_detail_label, detail);

    for (int i = 0; i < FINDER_ASSIST_PRESET_COUNT; i++) {
        lv_obj_t *btn = g_assist_preset_btns[i];
        if (btn == NULL) continue;
        bool avail = !seen || (mask & (1u << i));
        set_obj_shown(btn, avail);
        bool selected = (g_assist_selected_idx == (uint8_t)i);
        lv_obj_set_style_bg_color(btn, lv_color_hex(selected ? p->btn_active : p->btn), 0);
        set_button_enabled(btn, !active && avail);
    }
    bool selected_available = !seen || (mask & (1u << g_assist_selected_idx));
    bool can_start = !active && selected_available &&
                     (snap.assist_ready || !seen || snap.assist_have_current);
    set_obj_shown(g_assist_btn_start, true);
    set_button_enabled(g_assist_btn_start, can_start);
    if (active) {
        set_button_text(g_assist_btn_cancel,
                        snap.assist_cancelling ? "Cancelling..." : "CANCEL");
        set_button_enabled(g_assist_btn_cancel, !snap.assist_cancelling);
    } else {
        set_button_text(g_assist_btn_cancel, "Close");
        set_button_enabled(g_assist_btn_cancel, true);
    }
    lv_obj_set_style_bg_color(g_assist_btn_start,
                              lv_color_hex(p->btn), 0);
    lv_obj_set_style_bg_color(g_assist_btn_cancel,
                              lv_color_hex(p->btn), 0);
}

static void build_solve_assist_modal(lv_obj_t *scr)
{
    const theme_palette_t *p = pal();
    g_assist_modal = lv_obj_create(scr);
    lv_obj_remove_style_all(g_assist_modal);
    lv_obj_set_pos(g_assist_modal, 0, 0);
    lv_obj_set_size(g_assist_modal, SCREEN_W, SCREEN_H);
    lv_obj_set_style_bg_color(g_assist_modal, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_assist_modal, LV_OPA_COVER, 0);
    lv_obj_remove_flag(g_assist_modal, LV_OBJ_FLAG_SCROLLABLE);

    g_assist_panel = lv_obj_create(g_assist_modal);
    lv_obj_remove_style_all(g_assist_panel);
    lv_obj_set_pos(g_assist_panel, 40, 90);
    lv_obj_set_size(g_assist_panel, 640, 520);
    lv_obj_set_style_bg_color(g_assist_panel, lv_color_hex(p->panel), 0);
    lv_obj_set_style_bg_opa(g_assist_panel, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(g_assist_panel, 2, 0);
    lv_obj_set_style_border_color(g_assist_panel, lv_color_hex(p->border), 0);
    lv_obj_set_style_radius(g_assist_panel, 14, 0);
    lv_obj_remove_flag(g_assist_panel, LV_OBJ_FLAG_SCROLLABLE);

    lv_obj_t *title = make_label(g_assist_panel, "SOLVE ASSIST", 24, 18, LBL_ACCENT);
    lv_obj_set_pos(title, 24, 18);
    lv_obj_set_size(title, 592, 36);
    lv_obj_set_style_text_font(title, &lv_font_montserrat_20, 0);

    g_assist_current_label = make_label(g_assist_panel, "Current exposure   --",
                                        24, 62, LBL_TEXT);
    lv_obj_set_pos(g_assist_current_label, 24, 62);
    lv_obj_set_size(g_assist_current_label, 592, 30);
    lv_obj_set_style_text_font(g_assist_current_label, &lv_font_montserrat_16, 0);

    g_assist_status_label = make_label(g_assist_panel, "Checking camera...",
                                       24, 96, LBL_INFO);
    lv_obj_set_pos(g_assist_status_label, 24, 96);
    lv_obj_set_size(g_assist_status_label, 592, 44);
    lv_obj_set_style_text_font(g_assist_status_label, &lv_font_montserrat_16, 0);
    lv_label_set_long_mode(g_assist_status_label, LV_LABEL_LONG_MODE_WRAP);

    for (int i = 0; i < FINDER_ASSIST_PRESET_COUNT; i++) {
        int col = i % 3;
        int row = i / 3;
        int x = 20 + col * 200;
        int y = 150 + row * 70;
        g_assist_preset_btns[i] = make_button(g_assist_panel,
                                              k_assist_preset_labels[i],
                                              x, y, 184, 60, assist_preset_cb);
        lv_obj_set_user_data(g_assist_preset_btns[i], (void *)(intptr_t)i);
        lv_obj_set_style_text_font(lv_obj_get_child(g_assist_preset_btns[i], 0),
                                   &lv_font_montserrat_16, 0);
    }

    g_assist_note_label = make_label(g_assist_panel, "Gain unchanged", 24, 294, LBL_DIM);
    lv_obj_set_pos(g_assist_note_label, 24, 294);
    lv_obj_set_size(g_assist_note_label, 592, 26);
    lv_obj_set_style_text_font(g_assist_note_label, &lv_font_montserrat_14, 0);

    g_assist_detail_label = make_label(g_assist_panel, "", 24, 326, LBL_DIM);
    lv_obj_set_pos(g_assist_detail_label, 24, 326);
    lv_obj_set_size(g_assist_detail_label, 592, 76);
    lv_obj_set_style_text_font(g_assist_detail_label, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_assist_detail_label, LV_LABEL_LONG_MODE_WRAP);

    g_assist_btn_start = make_button(g_assist_panel, "START", 20, 436, 286, 66,
                                     assist_start_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_assist_btn_start, 0),
                               &lv_font_montserrat_20, 0);
    g_assist_btn_cancel = make_button(g_assist_panel, "Close", 320, 436, 300, 66,
                                      assist_cancel_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_assist_btn_cancel, 0),
                               &lv_font_montserrat_20, 0);
    lv_obj_add_flag(g_assist_modal, LV_OBJ_FLAG_HIDDEN);
}

static void target_lock_chip_cb(lv_event_t *e)
{
    (void)e;
    if (g_calibrating || !g_lock_view_cache.active) {
        return;
    }
    target_modal_open(TARGET_MODAL_DETAIL);
}

/* Refresh locked marker/bracket/label and compact chip.  Display transforms
 * only move the marker; the host offset/ring relation is never recomputed. */
static void refresh_target_lock_ui(const app_state_t *snap,
                                   const finder_prefs_t *prefs, bool paired,
                                   const finder_view_t *view,
                                   const finder_transform_t *tr)
{
    lock_view_t lv;
    lock_view_from_snap(snap, prefs, paired, &lv);
    g_lock_view_cache = lv;
    if (g_calibrating || !lv.active) {
        lock_marker_hide();
        if (g_lock_chip != NULL) {
            lv_obj_add_flag(g_lock_chip, LV_OBJ_FLAG_HIDDEN);
        }
        g_lock_chip_rect_visible = false;
        return;
    }
    /* Compact always-visible locked line (also in immersive mode). */
    if (g_lock_chip != NULL) {
        lv_obj_t *lbl = lv_obj_get_child(g_lock_chip, 0);
        if (lbl != NULL) {
            lv_label_set_text(lbl, lv.summary);
        }
        int chip_w = (int)strlen(lv.summary) * 8 + 24;
        if (chip_w < 96) chip_w = 96;
        if (chip_w > SCREEN_W - 16) chip_w = SCREEN_W - 16;
        int chip_y = g_view_h - FINDER_LOCK_CHIP_H - FINDER_LOCK_CHIP_MARGIN;
        if (chip_y < 8) chip_y = 8;
        lv_obj_set_pos(g_lock_chip, FINDER_LOCK_CHIP_X, chip_y);
        lv_obj_set_size(g_lock_chip, chip_w, FINDER_LOCK_CHIP_H);
        if (lbl != NULL) {
            lv_obj_set_width(lbl, chip_w - 12);
            lv_label_set_long_mode(lbl, LV_LABEL_LONG_MODE_DOTS);
        }
        lv_obj_remove_flag(g_lock_chip, LV_OBJ_FLAG_HIDDEN);
        int origin_y = g_immersive ? 0 : STATUS_H;
        g_lock_chip_rect_x = FINDER_LOCK_CHIP_X;
        g_lock_chip_rect_y = origin_y + chip_y;
        g_lock_chip_rect_w = chip_w;
        g_lock_chip_rect_h = FINDER_LOCK_CHIP_H;
        g_lock_chip_rect_visible = true;
    }
    lock_marker_hide();
    if (view == NULL || tr == NULL || !tr->valid || !lv.pixel_ok || !lv.in_frame) {
        return;
    }
    float sx = 0.0f, sy = 0.0f;
    if (!finder_coords_frame_to_screen(view, tr, lv.target_px, lv.target_py, &sx, &sy)) {
        return;
    }
    float lx = sx - view->view_x;
    float ly = sy - view->view_y;
    float ix0 = tr->img_left - view->view_x;
    float iy0 = tr->img_top - view->view_y;
    float ix1 = ix0 + view->img_w * tr->scale;
    float iy1 = iy0 + view->img_h * tr->scale;
    float vx0 = ix0 > 0.0f ? ix0 : 0.0f;
    float vy0 = iy0 > 0.0f ? iy0 : 0.0f;
    float vx1 = ix1 < view->view_w ? ix1 : view->view_w;
    float vy1 = iy1 < view->view_h ? iy1 : view->view_h;
    int vx0i = (int)ceilf(vx0), vy0i = (int)ceilf(vy0);
    int vx1i = (int)floorf(vx1), vy1i = (int)floorf(vy1);
    if (vx1i <= vx0i || vy1i <= vy0i ||
        lx < (float)vx0i || lx > (float)vx1i ||
        ly < (float)vy0i || ly > (float)vy1i) {
        return;   /* target inside camera frame but outside current zoomed viewport */
    }
    int cx = (int)lroundf(lx);
    int cy = (int)lroundf(ly);
    lock_marker_place(cx, cy);
    int lw = (int)strlen(lv.id) * FINDER_LOCK_LABEL_CHAR_W + 8;
    int lh = FINDER_LOCK_LABEL_H;
    int plx = 0, ply = 0;
    bool label_ok = finder_lock_label_box(cx, cy, lw, lh, vx0i, vy0i, vx1i, vy1i,
                                          (int)view->view_w, (int)view->view_h,
                                          &plx, &ply);
    if (g_lock_label != NULL) {
        if (label_ok) {
            lv_label_set_text(g_lock_label, lv.id);
            lv_obj_set_pos(g_lock_label, plx, ply);
            lv_obj_set_size(g_lock_label, lw, lh);
            lv_obj_remove_flag(g_lock_label, LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_add_flag(g_lock_label, LV_OBJ_FLAG_HIDDEN);
        }
    }
    g_lock_geom.marker_visible = true;
    g_lock_geom.marker_sx = sx;
    g_lock_geom.marker_sy = sy;
    if (label_ok) {
        g_lock_geom.label_visible = true;
        g_lock_geom.label_sx = (int)lroundf(view->view_x) + plx;
        g_lock_geom.label_sy = (int)lroundf(view->view_y) + ply;
        g_lock_geom.label_w = lw;
        g_lock_geom.label_h = lh;
    }
}

static bool target_lock_handle_single_tap(int x, int y)
{
    int hits[FINDER_LOCK_CANDIDATES_MAX];
    int n = finder_lock_hit_test(g_hit_targets, g_hit_count, (float)x, (float)y,
                                 FINDER_LOCK_TOUCH_RADIUS_PX,
                                 hits, FINDER_LOCK_CANDIDATES_MAX);
    if (n <= 0) {
        return false;   /* blank preview tap -> existing immersive toggle */
    }
    if (n == 1) {
        finder_hit_meta_t *m = &g_hit_meta[hits[0]];
        if (m->locked) {
            target_modal_open(TARGET_MODAL_DETAIL);
        } else {
            g_popup_target = *m;
            target_modal_open(TARGET_MODAL_INFO);
        }
        return true;
    }
    g_target_candidate_n = 0;
    for (int i = 0; i < n && g_target_candidate_n < FINDER_LOCK_CANDIDATES_MAX; i++) {
        g_target_candidates[g_target_candidate_n++] = g_hit_meta[hits[i]];
    }
    target_modal_open(TARGET_MODAL_CANDIDATES);
    return true;
}

static void build_sleep_overlay(void)
{
    g_sleep_overlay = lv_obj_create(lv_layer_top());
    lv_obj_remove_style_all(g_sleep_overlay);
    lv_obj_set_pos(g_sleep_overlay, 0, 0);
    lv_obj_set_size(g_sleep_overlay, SCREEN_W, SCREEN_H);
    lv_obj_set_style_bg_color(g_sleep_overlay, lv_color_hex(0x000000), 0);
    lv_obj_set_style_bg_opa(g_sleep_overlay, LV_OPA_COVER, 0);
    lv_obj_add_flag(g_sleep_overlay, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_remove_flag(g_sleep_overlay, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(g_sleep_overlay, LV_OBJ_FLAG_HIDDEN);
}

static void build_calibration_controls(lv_obj_t *dock)
{
    const theme_palette_t *p = pal();
    g_cal_panel = lv_obj_create(dock);
    lv_obj_remove_style_all(g_cal_panel);
    lv_obj_set_pos(g_cal_panel, 0, 0);
    lv_obj_set_size(g_cal_panel, SCREEN_W, SCREEN_H - DOCK_Y);
    lv_obj_set_style_bg_color(g_cal_panel, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_cal_panel, LV_OPA_COVER, 0);
    lv_obj_remove_flag(g_cal_panel, LV_OBJ_FLAG_SCROLLABLE);

    static const char *const arrow_labels[4] = {"<", "^", "v", ">"};
    for (int i = 0; i < 4; i++) {
        g_cal_arrow_btns[i] = make_button(g_cal_panel, arrow_labels[i], 4 + i * 48, 4,
                                          44, 44, calibration_fine_cb);
        lv_obj_set_user_data(g_cal_arrow_btns[i], (void *)(intptr_t)i);
        lv_obj_set_style_text_font(lv_obj_get_child(g_cal_arrow_btns[i], 0),
                                   &lv_font_montserrat_20, 0);
    }
    g_cal_center_btn = make_button(g_cal_panel, "To center", 198, 4, 146, 44,
                                   calibration_center_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_cal_center_btn, 0),
                               &lv_font_montserrat_14, 0);
    g_cal_save_btn = make_button(g_cal_panel, "Save", 352, 4, 170, 44,
                                 calibration_save_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_cal_save_btn, 0),
                               &lv_font_montserrat_20, 0);
    g_cal_cancel_btn = make_button(g_cal_panel, "Cancel", 530, 4, 182, 44,
                                   calibration_cancel_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_cal_cancel_btn, 0),
                               &lv_font_montserrat_20, 0);

    g_cal_guide_label = make_label(g_cal_panel,
        "Center bright star in eyepiece; tap same star on preview. Pinch zoom or arrows.",
        8, 54, LBL_DIM);
    lv_obj_set_width(g_cal_guide_label, 704);
    lv_obj_set_style_text_font(g_cal_guide_label, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_cal_guide_label, LV_LABEL_LONG_MODE_DOTS);

    g_cal_info_label = make_label(g_cal_panel, "Calibration --", 8, 78, LBL_TEXT);
    lv_obj_set_width(g_cal_info_label, 704);
    lv_obj_set_height(g_cal_info_label, 42);
    lv_obj_set_style_text_font(g_cal_info_label, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_cal_info_label, LV_LABEL_LONG_MODE_WRAP);

    lv_obj_add_flag(g_cal_panel, LV_OBJ_FLAG_HIDDEN);
}

#if FINDER_SIM_STOP_ENABLED
/* ---- Phase 15R1 shared STOP interaction judgement ------------------------
 * One snapshot (g_stop_in -> g_stop_view) built by stop_ui_refresh() from
 * the actual LVGL objects is consumed by rendering, the raw touch machine,
 * preview gesture admission and the status-bar long press.  Every hit test
 * uses the fixed screen rectangle FINDER_STOP_BTN_X/Y/W/H on lv_layer_top();
 * the preview image transform never moves it. */

static bool stop_occluded_by_cancelling_modal(void)
{
    /* Every page keeps its controls out of the STOP rectangle in SIM builds
     * (EXP/GAIN page Close and overlay Back are shifted below it, primary
     * pages are cropped to y 84..720 and STOP is raised on layer_top).  The
     * EXP/GAIN parameter page still pauses preview and dims the STOP label
     * to an explicit UNAVAILABLE while it is open; STOP remains visible,
     * first-press local feedback only, never hidden. */
    return g_params_open && g_param_modal != NULL &&
           !lv_obj_has_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);
}

/* True while update_ui is about to show/hide a page (modal, picker, parameter
 * or overlay page).  The generation is bumped and STOP hit is revoked before
 * the page visibility changes; the refresh at the end of the same tick
 * re-evaluates STOP for the new page. */
static void stop_modal_list(lv_obj_t **t)
{
    t[0] = g_modal; t[1] = g_alignment_modal; t[2] = g_view_modal;
    t[3] = g_target_modal; t[4] = g_assist_modal; t[5] = g_camera_modal;
    t[6] = g_camera_picker_modal; t[7] = g_cam_confirm_modal;
    t[8] = g_startup_modal; t[9] = g_sync_modal;
}

static bool stop_modal_page_changing(void)
{
    if (g_modal_open != modal_any_open() || g_params_open ||
        (g_overlay_modal != NULL &&
         !lv_obj_has_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN))) {
        return true;
    }
    /* A modal object that became visible (was hidden on the previous
     * snapshot) is a page switch even if g_modal_open lags. */
    lv_obj_t *track[10];
    stop_modal_list(track);
    for (size_t i = 0; i < 10; i++) {
        lv_obj_t *m = track[i];
        if (m != NULL && !lv_obj_has_flag(m, LV_OBJ_FLAG_HIDDEN) &&
            !g_stop_modal_was_shown[i]) {
            return true;
        }
    }
    return false;
}

static void stop_modal_track(void)
{
    lv_obj_t *track[10];
    stop_modal_list(track);
    for (size_t i = 0; i < 10; i++) {
        g_stop_modal_was_shown[i] = (track[i] != NULL) &&
            !lv_obj_has_flag(track[i], LV_OBJ_FLAG_HIDDEN);
    }
}

static void stop_ui_gen_revoke(void)
{
    stop_page_generation_bump();
    stop_scan_reset_edges();
    g_stop_view_valid = false;
    /* New page: track the modal objects of this page right away so the next
     * tick does not read the still-old snapshot as another page change. */
    stop_modal_track();
}

static void build_stop_controls(void)
{
    g_stop_btn = lv_button_create(lv_layer_top());
    lv_obj_set_pos(g_stop_btn, FINDER_STOP_BTN_X, FINDER_STOP_BTN_Y);
    lv_obj_set_size(g_stop_btn, FINDER_STOP_BTN_W, FINDER_STOP_BTN_H);
    lv_obj_remove_flag(g_stop_btn, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_style_radius(g_stop_btn, 10, 0);
    lv_obj_set_style_shadow_width(g_stop_btn, 0, 0);
    lv_obj_set_style_border_width(g_stop_btn, 3, 0);
    lv_obj_set_style_pad_all(g_stop_btn, 0, 0);

    /* Row 1: SIM ONLY marker (left) and the STOP title (right).  Row 2: the
     * result/status text across the inner width; every state label fits at
     * montserrat 14 without ellipsis.  No two labels share pixels. */
    g_stop_sim_label = lv_label_create(g_stop_btn);
    lv_label_set_text(g_stop_sim_label, "SIM ONLY");
    lv_obj_set_style_text_font(g_stop_sim_label, &lv_font_montserrat_14, 0);
    lv_obj_align(g_stop_sim_label, LV_ALIGN_TOP_LEFT, 8, 5);

    g_stop_title_label = lv_label_create(g_stop_btn);
    lv_label_set_text(g_stop_title_label, "STOP");
    lv_obj_set_style_text_font(g_stop_title_label, &lv_font_montserrat_20, 0);
    lv_obj_align(g_stop_title_label, LV_ALIGN_TOP_RIGHT, -8, 2);

    g_stop_status_label = lv_label_create(g_stop_btn);
    lv_label_set_text(g_stop_status_label, "");
    lv_obj_set_style_text_font(g_stop_status_label, &lv_font_montserrat_14, 0);
    lv_obj_set_width(g_stop_status_label, FINDER_STOP_BTN_W - 12);
    lv_obj_set_style_text_align(g_stop_status_label, LV_TEXT_ALIGN_RIGHT, 0);
    lv_label_set_long_mode(g_stop_status_label, LV_LABEL_LONG_MODE_DOTS);
    lv_obj_align(g_stop_status_label, LV_ALIGN_BOTTOM_RIGHT, -6, -4);

    /* Trigger source: the raw touch machine only.  The LVGL button carries
     * no event callback, so one contact can never trigger twice. */
    finder_stop_touch_reset(&g_stop_touch);
    g_stop_ui_was_active = false;
    g_stop_view_valid = false;
    g_stop_button_has_inflight = false;
    lv_obj_move_foreground(g_stop_btn);
    stop_ui_refresh();
}

static int stop_layout_want_state(void)
{
    return (g_immersive ? 1 : 0) | (s_startup_ui_visible ? 2 : 0);
}

/* SIM-only page layout around the 180x80 STOP block (510..690, 2..82).
 * The dock container doubles as the original 720x720 page: it is shifted
 * down to y=FINDER_STOP_SHIFT_Y (84), so the status bar strip of the page
 * is y 84..136, the preview is y 136..676 and the dock rows are
 * y 676..720 -- i.e. every original dock-level row keeps its layout and
 * nothing sits inside the STOP rectangle (x >= 450, y 0..84) except the
 * status bar strip rows x 8..444 (left text) and EXP/GAIN (x 138..444).
 * The +/- zoom buttons (children of the preview) shift down an extra 32 px
 * (FINDER_STOP_ZOOM_DY) so they sit below the STOP block:
 * screen y 114..170 (+, y 30..86 inside preview) and 180..236.  In
 * immersive mode the page fills y 84..720 and the zoom buttons are hidden.
 * The default build never compiles this and keeps its original geometry. */
static void stop_layout_apply_now(void)
{
    int want = stop_layout_want_state();
    int page_h = SCREEN_H - FINDER_STOP_SHIFT_Y;     /* 636 */
    /* Phase 15R4A-4: one effective viewport shared by layout and touch.
     * The 180x80 STOP block owns screen y 0..83; below it the page holds the
     * status strip (normal, y 84..136), the preview (normal y 136..592,
     * immersive y 84..720) and the dock row (normal y 592..720).  The preview
     * no longer extends under the dock row. */
    int preview_y = (want & 1) ? FINDER_STOP_SHIFT_Y : FINDER_STOP_SHIFT_Y + STATUS_H;
    int preview_h = (want & 1) ? page_h : (DOCK_Y - (FINDER_STOP_SHIFT_Y + STATUS_H));
    if (g_dock != NULL) {
        if (want & 1) {
            lv_obj_add_flag(g_dock, LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_remove_flag(g_dock, LV_OBJ_FLAG_HIDDEN);
            lv_obj_set_pos(g_dock, 0, DOCK_Y);
            lv_obj_set_size(g_dock, SCREEN_W, SCREEN_H - DOCK_Y);
        }
    }
    if (g_status_bar != NULL) {
        if (want & 1) {
            lv_obj_add_flag(g_status_bar, LV_OBJ_FLAG_HIDDEN);       /* immersive */
        } else {
            lv_obj_remove_flag(g_status_bar, LV_OBJ_FLAG_HIDDEN);
            lv_obj_set_pos(g_status_bar, 0, FINDER_STOP_SHIFT_Y);   /* y 84..136 */
            lv_obj_set_size(g_status_bar, SCREEN_W, STATUS_H);
        }
    }
    if (g_preview != NULL) {
        lv_obj_set_pos(g_preview, 0, preview_y);
        lv_obj_set_size(g_preview, SCREEN_W, preview_h);
    }
    /* The reticle layer is a child of g_preview: it fills the preview. */
    if (g_reticle_layer != NULL) {
        lv_obj_set_pos(g_reticle_layer, 0, 0);
        lv_obj_set_size(g_reticle_layer, SCREEN_W, preview_h);
    }
    /* +/- zoom buttons are children of g_preview (normal only, 10+32 and
     * 76+32 inside it): + at screen y 136+42=178, - at 244; wholly below the
     * STOP rect (y<82).  Immersive hides them (stop_layout_hide_page). */
    if (g_zoom_in_btn != NULL) {
        lv_obj_set_pos(g_zoom_in_btn, FINDER_ZOOM_BTN_X, 10 + FINDER_STOP_ZOOM_DY);
    }
    if (g_zoom_out_btn != NULL) {
        lv_obj_set_pos(g_zoom_out_btn, FINDER_ZOOM_BTN_X, 76 + FINDER_STOP_ZOOM_DY);
    }
    /* Calibration controls replace the dock row buttons at the bottom of the
     * normal page (same 128 px dock row, below the preview).  Created with
     * the default-build constants; SIM re-places the copies in the layout. */
    if (g_cal_panel != NULL) {
        lv_obj_set_pos(g_cal_panel, 0, 0);
        lv_obj_set_size(g_cal_panel, SCREEN_W, SCREEN_H - DOCK_Y);
        if (g_cal_info_label != NULL) {
            lv_obj_set_pos(g_cal_info_label, 8, 78);
            lv_obj_set_height(g_cal_info_label, SCREEN_H - DOCK_Y - 82);
        }
    }
    g_view_h = preview_h;
    s_stop_layout_done = stop_layout_want_state();
    g_stop_layout_pending = false;
    stop_ui_modal_top_apply();
    stop_modal_track();
}

static void stop_ui_layout_request(void)
{
    /* Page switch: new page generation revokes hit eligibility and the
     * foreground at once; press edges from the old page are dropped. */
    stop_page_generation_bump();
    stop_scan_reset_edges();
    g_stop_view_valid = false;
    if (stop_layout_want_state() != s_stop_layout_done) {
        g_stop_layout_pending = true;
        g_stop_view_valid = false;
        g_stop_in.screen_on = g_screen_on;
        g_stop_in.control_ready = false;
        if (g_stop_btn != NULL) {
            lv_obj_add_flag(g_stop_btn, LV_OBJ_FLAG_HIDDEN);
        }
        return;
    }
    stop_ui_refresh();
}

static void stop_invalidate_local_projection(void)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    s_overlay_epoch++;
    if (s_state.lock.active) {
        lock_clear_position_locked(&s_state.lock);
        s_state.lock.seq++;
    }
    s_state.overlay_valid = false;
    s_state.target_n = 0;
    /* Reject any late FRESH reply carrying the pre-STOP solution id even if
     * the local state was still SOLVING when STOP was pressed. */
    if (s_state.solution_id[0] != '\0') {
        snprintf(s_state.validity_rejected_id,
                 sizeof(s_state.validity_rejected_id), "%s",
                 s_state.solution_id);
        s_state.validity_requires_resolve = true;
    }
    if (s_state.validity_seen &&
        (s_state.solution_state == SOLVE_VAL_FRESH ||
         s_state.solution_state == SOLVE_VAL_SOLVING)) {
        s_state.solution_state = SOLVE_VAL_UNKNOWN;
        snprintf(s_state.solution_reason, sizeof(s_state.solution_reason), "%s",
                 "finder_stop");
        s_state.solution_age_known = false;
        s_state.validity_last_host_ok_ms = 0;
    }
    xSemaphoreGive(s_state_lock);
    s_preview_force_gen++;
    target_lock_force_recheck();
}

static uint32_t stop_interaction_blockers(bool screen_on, bool wake_swallow_now,
                                          bool occluded)
{
    uint32_t blockers = 0;
    if (!screen_on || wake_swallow_now) {
        /* Screen off, or the wake contact has not been released yet. */
        blockers |= FINDER_STOP_BLOCK_HIDDEN;
    }
    if (g_stop_btn == NULL || g_stop_title_label == NULL ||
        g_stop_status_label == NULL || g_stop_sim_label == NULL ||
        g_stop_layout_pending || s_stop_layout_done < 0) {
        blockers |= FINDER_STOP_BLOCK_NOT_READY;
    }
    if (occluded) {
        blockers |= FINDER_STOP_BLOCK_OCCLUDED;
    }
    return blockers;
}

/* Single trigger source, reached only from the raw touch machine after the
 * shared gated touch update produced a fresh press on the visible button.
 * Invalid/hidden contacts never call this (no side effect).  A visible press
 * retires old projection and cancels unsubmitted Sync first; only a usable
 * simulation channel registers one request, and the return value names the
 * exact outcome. */
static finder_stop_press_result_t stop_button_trigger(int count)
{
    if (!g_stop_view_valid && g_screen_on && !g_stop_layout_pending &&
        !g_stop_apply_pending && s_stop_layout_done >= 0 &&
        stop_layout_want_state() == s_stop_layout_done) {
        /* The shared status lock is taken only for the short STOP/Sync
         * step below, never across the simulated STOP channel call. */
        stop_ui_refresh();
    }
    uint32_t blockers = stop_interaction_blockers(g_screen_on, g_wake_swallow,
                                                  g_stop_in.occluded);
    finder_stop_press_result_t judge = finder_stop_press_judge(blockers, count);
    if (judge != FINDER_STOP_PRESS_STARTED) {
        return judge;
    }
    if (!g_stop_view_valid) {
        return FINDER_STOP_PRESS_NOT_READY;
    }
    if (!g_stop_view.drawn || g_stop_view.visibility == FINDER_STOP_VIS_HIDDEN) {
        return FINDER_STOP_PRESS_WAKE_ONLY;
    }
    if (!g_stop_view.hit_enabled) {
        /* Visible but not hittable on this page (occluded/unavailable). */
        return FINDER_STOP_PRESS_NOT_READY;
    }
    stop_invalidate_local_projection();
    if (s_state_lock != NULL) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        finder_sync_on_stop(&g_sync_ctx, esp_timer_get_time() / 1000);
        xSemaphoreGive(s_state_lock);
    }
    if (g_stop_view.visibility == FINDER_STOP_VIS_UNAVAILABLE) {
        /* Visible but no usable simulation link: local feedback only; no
         * write, no passthrough and nothing queued for a later reconnect.
         * The Sync confirmation stays cancelled. */
        g_stop_button_has_inflight = false;
        return FINDER_STOP_PRESS_UNAVAILABLE;
    }
    if (g_stop_view.visibility == FINDER_STOP_VIS_BUSY &&
        g_stop_button_has_inflight) {
        /* Same in-flight request: merged, no duplicate command. */
        return FINDER_STOP_PRESS_ALREADY_ACTIVE;
    }
    /* usb_link_stop_press takes only its own STOP lock (5 ms timeout), never
     * s_state_lock or the ordinary request queue, registers the request and
     * gives the STOP task semaphore.  The return value is distinguished:
     * registered (STARTED), queue failure (NOT_READY) or capability gone. */
    bool started = usb_link_stop_press();
    finder_stop_press_result_t result = usb_link_stop_last_result();
    if (!started && result == FINDER_STOP_PRESS_IGNORED) {
        result = usb_link_stop_available() ? FINDER_STOP_PRESS_NOT_READY
                                           : FINDER_STOP_PRESS_UNAVAILABLE;
    }
    g_stop_button_has_inflight = started &&
        result == FINDER_STOP_PRESS_STARTED;
    return result;
}

/* Raw touch delivery used by update_ui (awake branch) and the key-scan
 * quick-tap fallback.  Counts are clamped to FINDER_STOP_TOUCH_MAX. */
static void stop_touch_deliver(int count, const int *xs, const int *ys,
                               bool wake_swallow_now)
{
    g_stop_dr.trigger = false;
    if (!g_screen_on || wake_swallow_now) {
        g_stop_in.screen_on = g_screen_on;
        g_stop_in.wake_settled = false;
        g_stop_in.control_ready = false;
        if (!g_screen_on) {
            g_stop_view_valid = false;
        }
        finder_stop_touch_update_gated(&g_stop_touch, &g_stop_in, count, xs, ys,
                                       &g_stop_dr);
        /* Black/wake contact: never a trigger edge of the next page. */
        g_stop_dr.trigger = false;
        return;
    }
    if (!g_stop_view_valid && !g_stop_layout_pending && !g_stop_apply_pending &&
        s_stop_layout_done >= 0 &&
        stop_layout_want_state() == s_stop_layout_done) {
        stop_ui_refresh();
    }
    finder_stop_touch_update_gated(&g_stop_touch, &g_stop_in, count, xs, ys,
                                   &g_stop_dr);
    if (g_stop_dr.trigger) {
        /* Keep only this bare press edge for the single trigger; the shared
         * consume flag belongs to the gesture machine of this tick (the
         * previous gesture's consume flag was already applied by update_ui
         * before calling us). */
        g_stop_dr.consume_gesture = false;
        (void)stop_button_trigger(count);
        stop_ui_refresh();
    }
}

static void stop_ui_refresh(void)
{
    if (g_stop_btn == NULL || g_stop_title_label == NULL ||
        g_stop_status_label == NULL || g_stop_sim_label == NULL) {
        g_stop_view_valid = false;
        return;
    }
    const theme_palette_t *p = pal();
    if (!g_screen_on) {
        /* Black: hidden, no hit, no STOP action.  The finger latch is kept
         * so a held finger cannot become a new press on the next page. */
        g_stop_in.screen_on = false;
        g_stop_in.wake_settled = false;
        g_stop_in.control_ready = false;
        g_stop_view_valid = false;
        lv_obj_add_flag(g_stop_btn, LV_OBJ_FLAG_HIDDEN);
        return;
    }
    if (g_stop_apply_pending) {
        /* Apply the page switch planned by this touch frame: chrome hide /
         * show, geometry, then STOP evaluated for the new page. */
        g_stop_apply_pending = false;
        stop_immersive_toggle_apply();
        return;
    }
    if (g_stop_layout_pending) {
        if (s_stop_layout_done < 0) {
            g_stop_view_valid = false;   /* objects not built yet */
            return;
        }
        /* Layout requested by a touch frame that has not been applied yet:
         * remain hidden and non-hittable (never test STOP on a stale page). */
        g_stop_view_valid = false;
        lv_obj_add_flag(g_stop_btn, LV_OBJ_FLAG_HIDDEN);
        return;
    }
    if (s_stop_layout_done < 0) {
        g_stop_view_valid = false;
        lv_obj_add_flag(g_stop_btn, LV_OBJ_FLAG_HIDDEN);
        return;
    }
    usb_link_stop_status_t st;
    usb_link_stop_status(&st);
    bool available = usb_link_stop_available();
    bool occluded = stop_occluded_by_cancelling_modal();
    g_stop_in.screen_on = true;
    g_stop_in.wake_settled = !g_wake_swallow;
    g_stop_in.control_ready = (s_stop_layout_done == stop_layout_want_state());
    g_stop_in.occluded = occluded;
    g_stop_in.x = FINDER_STOP_BTN_X;
    g_stop_in.y = FINDER_STOP_BTN_Y;
    g_stop_in.w = FINDER_STOP_BTN_W;
    g_stop_in.h = FINDER_STOP_BTN_H;
    g_stop_in.available = available;
    g_stop_in.in_flight = st.active;
    g_stop_in.state = st.state;
    finder_stop_view_eval(&g_stop_in, &g_stop_view);
    g_stop_view_valid = true;
    if (g_stop_view.drawn) {
        lv_obj_remove_flag(g_stop_btn, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_stop_btn);
    } else {
        lv_obj_add_flag(g_stop_btn, LV_OBJ_FLAG_HIDDEN);
    }
    lv_label_set_text(g_stop_status_label, g_stop_view.label);
    finder_stop_state_t shown = g_stop_view.shown_state;
#if FINDER_SIM_STOP_ENABLED
    /* Phase 15R4: bounded UI render/commit evidence (short reasons only;
     * no coordinates of the whole touch trajectory and no device data). */
    finder_obs_note_ui_render(g_stop_view.drawn,
                              g_stop_view.hit_enabled && !st.active,
                              st.active || occluded,
                              FINDER_OBS_SRC_UI,
                              !g_stop_view.drawn ? "hidden" :
                              (occluded ? "occluded" :
                               (st.active ? "inflight" : "")),
                              esp_timer_get_time() / 1000);
    int64_t obs_commit_ms = esp_timer_get_time() / 1000;
    bool obs_new_generation = st.generation != g_stop_obs_last_gen;
    if (st.state != g_stop_obs_last_state || obs_new_generation ||
        (!st.active && g_stop_obs_was_active)) {
        /* The commit is bound to the generation this refresh observed;
         * ACCEPTED is rendered before the next refresh promotes it. */
        finder_obs_note_ui_commit((int)st.state, st.generation,
                                  obs_commit_ms);
    }
    if (!g_stop_obs_avail_valid || available != g_stop_obs_last_available) {
        /* Capability/availability transition (operator-facing), recorded
         * on the default operation so it precedes the first press. */
        finder_obs_event(FINDER_OBS_SRC_CAP, "obs", "cap", obs_commit_ms,
                         available ? "bound" : "unbound",
                         st.active ? "inflight" : (g_wake_swallow ? "wake_swallow" :
                          (occluded ? "occluded" :
                           ((s_stop_layout_done < 0 || g_stop_layout_pending) ? "not_ready" :
                            (available ? "ready" : "no_capability")))));
        g_stop_obs_last_available = available;
        g_stop_obs_avail_valid = true;
    }
    g_stop_obs_last_state = (int)st.state;
    g_stop_obs_last_gen = st.generation;
    g_stop_obs_was_active = st.active;
#endif
    bool busy = g_stop_view.busy;
    bool stopped = shown == FINDER_STOP_STOPPED;
    bool unavailable = shown == FINDER_STOP_UNAVAILABLE;
    bool unconfirmed = shown == FINDER_STOP_UNCONFIRMED;
    uint32_t border = stopped ? p->ok : (unavailable ? p->dim :
                                         (unconfirmed ? p->info : p->bad));
    lv_obj_set_style_bg_color(g_stop_btn,
                              lv_color_hex(busy ? p->btn_active : p->panel), 0);
    lv_obj_set_style_bg_color(g_stop_btn, lv_color_hex(p->btn_active),
                              LV_STATE_PRESSED);
    lv_obj_set_style_border_color(g_stop_btn, lv_color_hex(border), 0);
    lv_obj_set_style_border_color(g_stop_btn, lv_color_hex(p->bad),
                                  LV_STATE_PRESSED);
    lv_obj_set_style_border_width(g_stop_btn, 3, 0);
    lv_obj_set_style_text_color(g_stop_sim_label, lv_color_hex(p->accent), 0);
    lv_obj_set_style_text_color(g_stop_title_label,
        lv_color_hex(unavailable ? p->dim : p->text), 0);
    lv_obj_set_style_text_color(g_stop_status_label,
                                lv_color_hex(border), 0);
    if (!available || !st.active) {
        g_stop_button_has_inflight = false;
    }
    if (g_stop_ui_was_active && !st.active) {
        /* STOP finished: request a fresh full preview and allow re-resolve. */
        s_preview_force_gen++;
        target_lock_force_recheck();
    }
    g_stop_ui_was_active = st.active;
    /* ACCEPTED is rendered as Stopping... for at least one UI frame before
     * promoting to the verified terminal state on the next refresh.  Phase
     * 15R3: the UI only confirms the generation it actually rendered; a stale
     * snapshot or a newer press can never be promoted by this refresh. */
    usb_link_stop_ui_observed(st.active ? st.generation : 0);
    stop_modal_track();
}

/* ---- SIM-only crop of the top of full-screen pages ---------------------
 * The STOP block covers screen x=[510,690), y=[2,82).  Full-screen pages
 * (primary modals and the startup/Sync/camera pages) are cropped to
 * y=84..720 so the STOP block is never covered; children sitting in the
 * top strip move down by FINDER_CROP_DY.  EXP and overlay pages keep their
 * isolated Close/Back in the STOP rectangle: STOP stays visible there but
 * is marked unavailable (see stop_occluded_by_cancelling_modal). */
static bool g_crop_applied = false;
static bool g_stop_panels_shifted = false;

static void stop_modal_crop_top(lv_obj_t *modal)
{
    if (modal == NULL) {
        return;
    }
    lv_obj_set_pos(modal, 0, FINDER_STOP_SHIFT_Y);
    lv_obj_set_size(modal, SCREEN_W, SCREEN_H - FINDER_STOP_SHIFT_Y);
    if (modal == g_overlay_modal || modal == g_param_modal) {
        return;
    }
    uint32_t n = lv_obj_get_child_count(modal);
    for (uint32_t i = 0; i < n; i++) {
        lv_obj_t *child = lv_obj_get_child(modal, (int)i);
        int cy = lv_obj_get_y(child);
        if (cy < FINDER_STOP_SHIFT_Y) {
            lv_obj_set_pos(child, lv_obj_get_x(child), cy + FINDER_CROP_DY);
        }
    }
}

static void stop_modal_shown(lv_obj_t *modal)
{
    if (modal == NULL) {
        return;
    }
    stop_modal_crop_top(modal);
}

static void stop_modal_panel_shift(lv_obj_t *modal, lv_obj_t **slot, int y)
{
    /* Shift a full-screen page's main panel down by FINDER_CROP_DY so its
     * title row starts below the STOP block (Stop changes no geometry of the
     * default build). */
    if (modal == NULL || modal == g_overlay_modal || modal == g_param_modal ||
        *slot == NULL) {
        return;
    }
    if (lv_obj_get_y(*slot) < FINDER_STOP_SHIFT_Y) {
        lv_obj_set_pos(*slot, lv_obj_get_x(*slot), y + FINDER_CROP_DY);
    }
}

static void stop_modal_panels_shift(void)
{
    /* One-time SIM shift of the top-anchored panels of full-screen pages so
     * each page's title row starts below the STOP block (screen y 84). */
    stop_modal_panel_shift(g_modal, &g_modal_panel, 12);
    stop_modal_panel_shift(g_sys_modal, &g_sys_panel, 12);
    stop_modal_panel_shift(g_alignment_modal, &g_alignment_panel, 12);
    stop_modal_panel_shift(g_view_modal, &g_view_panel, 12);
    stop_modal_panel_shift(g_target_modal, &g_target_panel, 12);
    stop_modal_panel_shift(g_assist_modal, &g_assist_panel, 12);
}

static void stop_ui_modal_top_apply(void)
{
    /* Pages are cropped when first shown (stop_modal_shown) and once at
     * boot for every page object that exists. */
    lv_obj_t *mods[12] = {g_modal, g_overlay_modal, g_alignment_modal,
                          g_view_modal, g_target_modal, g_assist_modal,
                          g_param_modal, g_camera_modal, g_camera_picker_modal,
                          g_cam_confirm_modal, g_startup_modal, g_sync_modal};
    static bool done[12];
    if (!g_crop_applied) {
        g_crop_applied = true;
    }
    for (int i = 0; i < 12; i++) {
        if (done[i] || mods[i] == NULL) {
            continue;
        }
        done[i] = true;
        stop_modal_shown(mods[i]);
    }
    if (!g_stop_panels_shifted) {
        g_stop_panels_shifted = true;
        stop_modal_panels_shift();
    }
}

/* SIM pages stay cropped below the STOP block (stop_ui_modal_top_apply is
 * one-way); there is no restore path, so none is declared or defined. */

/* ---- Phase 15E SIM-only explicit Solve & Sync UI/workflow --------------- */

static bool sync_json_double(const cJSON *obj, const char *key, double *out)
{
    const cJSON *item = obj ? cJSON_GetObjectItem(obj, key) : NULL;
    if (!cJSON_IsNumber(item)) {
        return false;
    }
    *out = item->valuedouble;
    return true;
}

static void sync_json_text(const cJSON *obj, const char *key, char *out,
                           size_t out_len)
{
    if (out == NULL || out_len == 0) {
        return;
    }
    const cJSON *item = obj ? cJSON_GetObjectItem(obj, key) : NULL;
    if (cJSON_IsString(item) && item->valuestring != NULL) {
        snprintf(out, out_len, "%s", item->valuestring);
    }
}

static bool sync_modal_visible(void)
{
    bool visible = false;
    if (s_state_lock == NULL) {
        return false;
    }
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    visible = finder_sync_any_modal_visible(&g_sync_ctx);
    xSemaphoreGive(s_state_lock);
    return visible;
}

static void sync_ui_invalidate_external(const char *reason)
{
    if (s_state_lock == NULL) {
        return;
    }
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_sync_on_external_change(&g_sync_ctx, reason);
    xSemaphoreGive(s_state_lock);
}

static void sync_ui_link_lost(void)
{
    if (s_state_lock == NULL) {
        return;
    }
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_sync_on_link_lost(&g_sync_ctx);
    xSemaphoreGive(s_state_lock);
}

static void sync_entry_click_cb(lv_event_t *e)
{
    (void)e;
    if (!g_screen_on || s_state_lock == NULL || g_calibrating || g_modal_open) {
        return;
    }
    char profile[FINDER_SYNC_PROFILE_MAX] = "--";
    bool calibrated = false;
    const char *mount_text = "--";
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    mount_text = finder_camera_mount_state_text(
        (finder_mount_state_t)s_state.mount_state);
    if (s_state.optics.active_name[0] != '\0') {
        snprintf(profile, sizeof(profile), "%s", s_state.optics.active_name);
    } else if (s_state.optics.active_id[0] != '\0') {
        snprintf(profile, sizeof(profile), "%s", s_state.optics.active_id);
    }
    calibrated = strcmp(s_state.optics.active_state, "calibrated") == 0 &&
                 s_state.optics.active_point_valid;
    finder_sync_open_panel(&g_sync_ctx, calibrated, mount_text, profile,
                           esp_timer_get_time() / 1000);
    xSemaphoreGive(s_state_lock);
    sync_ui_refresh();
}

static void sync_start_click_cb(lv_event_t *e)
{
    (void)e;
    bool can_start = false;
    if (s_state_lock != NULL) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        can_start = finder_sync_can_start(&g_sync_ctx);
        xSemaphoreGive(s_state_lock);
    }
    if (can_start) {
        send_ui_cmd(CMD_SYNC_START, 0);
    } else {
        state_set_message(FINDER_SYNC_UNCALIBRATED_TEXT);
    }
    sync_ui_refresh();
}

static void sync_cancel_click_cb(lv_event_t *e)
{
    (void)e;
    bool send_cancel = false;
    if (s_state_lock != NULL) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        int64_t now_ms = esp_timer_get_time() / 1000;
        if (g_sync_ctx.state == FINDER_SYNC_STATE_CONFIRMING) {
            send_cancel = finder_sync_cancel(&g_sync_ctx,
                                             g_sync_ctx.generation, now_ms);
        } else if (g_sync_ctx.state == FINDER_SYNC_STATE_PANEL ||
                   g_sync_ctx.state == FINDER_SYNC_STATE_SOLVING ||
                   g_sync_ctx.state == FINDER_SYNC_STATE_PREPARING) {
            finder_sync_on_external_change(&g_sync_ctx, "cancelled");
        }
        xSemaphoreGive(s_state_lock);
    }
    if (send_cancel) {
        send_ui_cmd(CMD_SYNC_CANCEL, 0);
    }
    sync_ui_refresh();
}

static bool sync_current_point(int *x, int *y)
{
    lv_indev_t *indev = lv_indev_active();
    if (indev == NULL) {
        return false;
    }
    lv_point_t point;
    lv_indev_get_point(indev, &point);
    *x = point.x;
    *y = point.y;
    return true;
}

static void sync_confirm_pressed_cb(lv_event_t *e)
{
    (void)e;
    int x = 0, y = 0;
    if (!sync_current_point(&x, &y) || s_state_lock == NULL) {
        return;
    }
#if FINDER_SIM_STOP_ENABLED
    /* A STOP press (raw path) cancels confirmation first; the LVGL confirm
     * press must never re-arm it while STOP owns the gesture state. */
    if (g_stop_dr.consume_gesture) {
        return;
    }
#endif
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    uint32_t gen = g_sync_ctx.generation;
    (void)finder_sync_confirm_press(&g_sync_ctx, gen, x, y,
                                    esp_timer_get_time() / 1000);
    xSemaphoreGive(s_state_lock);
}

static void sync_confirm_released_cb(lv_event_t *e)
{
    (void)e;
    int x = 0, y = 0;
    if (!sync_current_point(&x, &y) || s_state_lock == NULL) {
        return;
    }
#if FINDER_SIM_STOP_ENABLED
    /* Safety net: a STOP contact or a quick-tap STOP in the same tick must
     * never also submit Sync (STOP cancels the unsubmitted confirmation). */
    if (g_stop_dr.consume_gesture || stop_scan_take_stop_tap(s_stop_touch_gen)) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        finder_sync_on_stop(&g_sync_ctx, esp_timer_get_time() / 1000);
        xSemaphoreGive(s_state_lock);
        sync_ui_refresh();
        return;
    }
#endif
    int contacts = bsp_touch_raw_count();
    bool trigger = false;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    uint32_t gen = g_sync_ctx.generation;
    trigger = finder_sync_confirm_release(&g_sync_ctx, gen, x, y, contacts,
                                          esp_timer_get_time() / 1000);
    xSemaphoreGive(s_state_lock);
    if (trigger) {
        send_ui_cmd(CMD_SYNC_CONFIRM, 0);
    }
    sync_ui_refresh();
}

static void sync_confirm_lost_cb(lv_event_t *e)
{
    (void)e;
    if (s_state_lock == NULL) {
        return;
    }
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_sync_confirm_disarm(&g_sync_ctx);
    xSemaphoreGive(s_state_lock);
}

static void build_sync_ui(lv_obj_t *scr)
{
    const theme_palette_t *p = pal();
    finder_sync_init(&g_sync_ctx);
    g_sync_last_state = FINDER_SYNC_STATE_IDLE;

    g_sync_entry_btn = make_button(scr, "Solve & Sync",
                                   FINDER_SYNC_ENTRY_X, FINDER_SYNC_ENTRY_Y,
                                   FINDER_SYNC_ENTRY_W, FINDER_SYNC_ENTRY_H,
                                   sync_entry_click_cb);
    if (g_sync_entry_btn != NULL) {
        lv_obj_set_style_bg_opa(g_sync_entry_btn, 210, 0);
        lv_obj_t *lbl = lv_obj_get_child(g_sync_entry_btn, 0);
        if (lbl != NULL) {
            lv_obj_set_style_text_font(lbl, &lv_font_montserrat_16, 0);
            lv_label_set_text(lbl, "Solve & Sync");
        }
    }

    g_sync_modal = lv_obj_create(scr);
    lv_obj_remove_style_all(g_sync_modal);
    lv_obj_set_pos(g_sync_modal, 0, 0);
    lv_obj_set_size(g_sync_modal, SCREEN_W, SCREEN_H);
    lv_obj_set_style_bg_color(g_sync_modal, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_sync_modal, LV_OPA_COVER, 0);
    lv_obj_remove_flag(g_sync_modal, LV_OBJ_FLAG_SCROLLABLE);

    g_sync_panel = lv_obj_create(g_sync_modal);
    lv_obj_remove_style_all(g_sync_panel);
    lv_obj_set_pos(g_sync_panel, FINDER_SYNC_PANEL_X, FINDER_SYNC_PANEL_Y);
    lv_obj_set_size(g_sync_panel, FINDER_SYNC_PANEL_W, FINDER_SYNC_PANEL_H);
    lv_obj_set_style_bg_color(g_sync_panel, lv_color_hex(p->panel), 0);
    lv_obj_set_style_bg_opa(g_sync_panel, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(g_sync_panel, 2, 0);
    lv_obj_set_style_border_color(g_sync_panel, lv_color_hex(p->border), 0);
    lv_obj_set_style_radius(g_sync_panel, 14, 0);
    lv_obj_remove_flag(g_sync_panel, LV_OBJ_FLAG_SCROLLABLE);

    g_sync_title_label = make_label(g_sync_panel, "Solve & Sync (SIM ONLY)",
                                    16, 14, LBL_ACCENT);
    lv_obj_set_width(g_sync_title_label, FINDER_SYNC_PANEL_W - 32);
    lv_obj_set_style_text_font(g_sync_title_label, &lv_font_montserrat_20, 0);
    lv_label_set_long_mode(g_sync_title_label, LV_LABEL_LONG_MODE_DOTS);

    g_sync_body_label = make_label(g_sync_panel, "", 16, 50, LBL_TEXT);
    lv_obj_set_width(g_sync_body_label, FINDER_SYNC_PANEL_W - 32);
    lv_obj_set_height(g_sync_body_label, 318);
    lv_obj_set_style_text_font(g_sync_body_label, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_sync_body_label, LV_LABEL_LONG_MODE_WRAP);

    g_sync_status_label = make_label(g_sync_panel, "", 16, 368, LBL_INFO);
    lv_obj_set_width(g_sync_status_label, FINDER_SYNC_PANEL_W - 32);
    lv_obj_set_style_text_font(g_sync_status_label, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_sync_status_label, LV_LABEL_LONG_MODE_DOTS);

    g_sync_close_btn = make_button(g_sync_panel, "Close", 392, 8, 80, 40,
                                   sync_cancel_click_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_sync_close_btn, 0),
                               &lv_font_montserrat_14, 0);

    int btn_x = FINDER_SYNC_CONFIRM_X - FINDER_SYNC_PANEL_X;
    int btn_y = FINDER_SYNC_CONFIRM_Y - FINDER_SYNC_PANEL_Y;
    int cancel_x = FINDER_SYNC_CANCEL_X - FINDER_SYNC_PANEL_X;
    g_sync_start_btn = make_button(g_sync_panel, "Start Solve",
                                   cancel_x, btn_y, FINDER_SYNC_CANCEL_W,
                                   FINDER_SYNC_CANCEL_H,
                                   sync_start_click_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_sync_start_btn, 0),
                               &lv_font_montserrat_14, 0);

    g_sync_confirm_btn = make_button(g_sync_panel, "Sync mount",
                                     btn_x, btn_y, FINDER_SYNC_CONFIRM_W,
                                     FINDER_SYNC_CONFIRM_H, NULL);
    lv_obj_set_style_text_font(lv_obj_get_child(g_sync_confirm_btn, 0),
                               &lv_font_montserrat_16, 0);
    lv_obj_add_event_cb(g_sync_confirm_btn, sync_confirm_pressed_cb,
                        LV_EVENT_PRESSED, NULL);
    lv_obj_add_event_cb(g_sync_confirm_btn, sync_confirm_released_cb,
                        LV_EVENT_RELEASED, NULL);
    lv_obj_add_event_cb(g_sync_confirm_btn, sync_confirm_lost_cb,
                        LV_EVENT_PRESS_LOST, NULL);

    g_sync_cancel_btn = make_button(g_sync_panel, "Cancel",
                                    cancel_x, btn_y, FINDER_SYNC_CANCEL_W,
                                    FINDER_SYNC_CANCEL_H, sync_cancel_click_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_sync_cancel_btn, 0),
                               &lv_font_montserrat_16, 0);

    lv_obj_add_flag(g_sync_start_btn, LV_OBJ_FLAG_HIDDEN);
    lv_obj_add_flag(g_sync_confirm_btn, LV_OBJ_FLAG_HIDDEN);
    lv_obj_add_flag(g_sync_cancel_btn, LV_OBJ_FLAG_HIDDEN);
    lv_obj_add_flag(g_sync_close_btn, LV_OBJ_FLAG_HIDDEN);
    lv_obj_add_flag(g_sync_modal, LV_OBJ_FLAG_HIDDEN);
}

static void sync_ui_refresh(void)
{
    if (g_sync_modal == NULL || g_sync_title_label == NULL ||
        g_sync_body_label == NULL || g_sync_status_label == NULL ||
        s_state_lock == NULL) {
        return;
    }
    int64_t now_ms = esp_timer_get_time() / 1000;
    finder_sync_ctx_t snap;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    finder_sync_tick(&g_sync_ctx, now_ms);
    snap = g_sync_ctx;
    xSemaphoreGive(s_state_lock);

    bool visible = finder_sync_any_modal_visible(&snap);
    if (visible) {
        lv_obj_remove_flag(g_sync_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_sync_modal);
    } else {
        lv_obj_add_flag(g_sync_modal, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_sync_entry_btn != NULL) {
        if (!g_screen_on || visible ||
            !finder_health_critical_ready()) {
            lv_obj_add_flag(g_sync_entry_btn, LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_remove_flag(g_sync_entry_btn, LV_OBJ_FLAG_HIDDEN);
        }
    }
#if FINDER_SIM_STOP_ENABLED
    /* 15R4A-5: Sync flow state transitions only (never per tick). */
    if ((uint8_t)snap.state != g_sync_obs_last_state) {
        finder_obs_event(FINDER_OBS_SRC_UI, "sync", "sync_state", now_ms,
                         finder_sync_state_name(snap.state), "");
        g_sync_obs_last_state = (uint8_t)snap.state;
    }
#endif
    if (snap.state != g_sync_last_state) {
        g_sync_last_state = snap.state;
        if (snap.message[0] != '\0' &&
            (snap.state == FINDER_SYNC_STATE_ACCEPTED ||
             snap.state == FINDER_SYNC_STATE_UNCONFIRMED ||
             snap.state == FINDER_SYNC_STATE_REJECTED ||
             snap.state == FINDER_SYNC_STATE_EXPIRED ||
             snap.state == FINDER_SYNC_STATE_CANCELLED)) {
            state_set_message(snap.message);
        }
    }
    if (!visible) {
        return;
    }

    bool show_start = snap.state == FINDER_SYNC_STATE_PANEL;
    bool show_confirm = snap.state == FINDER_SYNC_STATE_CONFIRMING;
    bool show_cancel = snap.state == FINDER_SYNC_STATE_SOLVING ||
                       snap.state == FINDER_SYNC_STATE_PREPARING ||
                       snap.state == FINDER_SYNC_STATE_CONFIRMING;
    int sync_btn_x = FINDER_SYNC_CONFIRM_X - FINDER_SYNC_PANEL_X;
    int sync_btn_y = FINDER_SYNC_CONFIRM_Y - FINDER_SYNC_PANEL_Y;
    int sync_cancel_x = FINDER_SYNC_CANCEL_X - FINDER_SYNC_PANEL_X;
    /* Start and Cancel share the right-hand slot (never the confirm rect);
     * the Sync mount button alone owns the left-hand rect. */
    ret_place(g_sync_start_btn, sync_cancel_x, sync_btn_y,
              FINDER_SYNC_CANCEL_W, FINDER_SYNC_CANCEL_H, show_start);
    ret_place(g_sync_confirm_btn, sync_btn_x, sync_btn_y,
              FINDER_SYNC_CONFIRM_W, FINDER_SYNC_CONFIRM_H, show_confirm);
    ret_place(g_sync_cancel_btn, sync_cancel_x, sync_btn_y,
              FINDER_SYNC_CANCEL_W, FINDER_SYNC_CANCEL_H, show_cancel);
    ret_place(g_sync_close_btn, 392, 8, 80, 40,
              snap.state == FINDER_SYNC_STATE_PANEL);

    char body[768];
    char status[128] = "";
    if (snap.state == FINDER_SYNC_STATE_PANEL) {
        lv_label_set_text(g_sync_title_label, "Solve & Sync (SIM ONLY)");
        snprintf(body, sizeof(body),
                 "SIM ONLY\n\nMount: %.40s\nProfile: %.40s\nCalibration: %.24s\n\n%.60s",
                 snap.mount_name[0] ? snap.mount_name : "--",
                 snap.profile_name[0] ? snap.profile_name : "--",
                 snap.calibrated ? "calibrated" : "uncalibrated",
                 snap.calibrated
                     ? "Explicit Solve first, then confirm on the next page."
                     : FINDER_SYNC_UNCALIBRATED_TEXT);
        lv_obj_set_style_bg_opa(g_sync_start_btn,
                                snap.calibrated ? LV_OPA_COVER : 110, 0);
    } else if (snap.state == FINDER_SYNC_STATE_SOLVING) {
        lv_label_set_text(g_sync_title_label, "Solve & Sync (SIM ONLY)");
        snprintf(body, sizeof(body),
                 "SIM ONLY\n\nSolving...\nMount: %.40s\nProfile: %.40s\n\nNo cached solution is reused.",
                 snap.mount_name[0] ? snap.mount_name : "--",
                 snap.profile_name[0] ? snap.profile_name : "--");
        snprintf(status, sizeof(status), "STOP remains available");
    } else if (snap.state == FINDER_SYNC_STATE_PREPARING) {
        lv_label_set_text(g_sync_title_label, "Solve & Sync (SIM ONLY)");
        snprintf(body, sizeof(body),
                 "SIM ONLY\n\nSolve complete.\nReading main scope center and checking WCS/calibration...");
        snprintf(status, sizeof(status), "STOP remains available");
    } else { /* CONFIRMING */
        lv_label_set_text(g_sync_title_label, FINDER_SYNC_LABEL_TEXT);
        double remain = (double)(snap.expires_ms - now_ms) / 1000.0;
        if (remain < 0.0) {
            remain = 0.0;
        }
        int n = snprintf(body, sizeof(body),
                         "SIM ONLY\n\nRA  %.9f h\nDec %+.9f deg\nProfile: %.40s\nMount: %.40s\nSolve age: %.1f s\nConfirm remaining: %.1f s\n",
                         snap.ra_hours, snap.dec_deg,
                         snap.profile_name[0] ? snap.profile_name : "--",
                         snap.mount_name[0] ? snap.mount_name : "--",
                         snap.solve_age_seconds, remain);
        if (n > 0 && (size_t)n < sizeof(body) && snap.has_camera_offset) {
            n += snprintf(body + n, sizeof(body) - (size_t)n,
                          "Camera center offset: %.3f deg\n",
                          snap.camera_center_offset_deg);
        }
        if (n > 0 && (size_t)n < sizeof(body) && snap.has_mount_separation) {
            n += snprintf(body + n, sizeof(body) - (size_t)n,
                          "Mount separation: %.3f deg\n",
                          snap.mount_separation_deg);
        }
        if (n > 0 && (size_t)n < sizeof(body)) {
            snprintf(body + n, sizeof(body) - (size_t)n, "\n%s",
                     FINDER_SYNC_WILL_UPDATE_TEXT);
        }
        snprintf(status, sizeof(status), "Cancel is default; Sync requires a new touch");
    }
    lv_label_set_text(g_sync_body_label, body);
    lv_label_set_text(g_sync_status_label, status);
}

static void sync_handle_prepare_response(uint32_t generation, esp_err_t link_err,
                                         link_response_t *resp)
{
    char intent[FINDER_SYNC_ID_BUF] = "";
    char solution[FINDER_SYNC_SOLUTION_BUF] = "";
    char pname[FINDER_SYNC_PROFILE_MAX] = "";
    char mname[FINDER_SYNC_MOUNT_MAX] = "";
    char mepoch[FINDER_SYNC_EPOCH_MAX] = "J2000";
    char msg[FINDER_SYNC_TEXT_MAX] = "";
    char reason[FINDER_SYNC_REASON_MAX] = "";
    double ra = 0.0, dec = 0.0, age = 0.0, expires_ms = 0.0;
    double offset = 0.0, separation = 0.0;
    bool has_offset = false, has_separation = false, ready = false;
    cJSON *root = NULL;
    if (link_err == ESP_OK && resp != NULL && resp->body != NULL &&
        resp->body[0] != '\0') {
        root = cJSON_Parse(resp->body);
    }
    const cJSON *result = NULL;
    if (root != NULL && cJSON_IsTrue(cJSON_GetObjectItem(root, "ok"))) {
        result = result_of(root);
    }
    if (result != NULL) {
        sync_json_text(result, "intent_id", intent, sizeof(intent));
        sync_json_text(result, "solution_id", solution, sizeof(solution));
        sync_json_text(result, "message", msg, sizeof(msg));
        sync_json_text(result, "reason", reason, sizeof(reason));
        double seconds = 0.0;
        bool epoch_ok = false;
        const cJSON *epoch = cJSON_GetObjectItem(result, "epoch");
        epoch_ok = cJSON_IsString(epoch) && epoch->valuestring != NULL &&
                   strcmp(epoch->valuestring, "J2000") == 0;
        if (sync_json_double(result, "expires_in_ms", &expires_ms)) {
            /* already milliseconds */
        } else if (sync_json_double(result, "expires_in_seconds", &seconds)) {
            expires_ms = seconds * 1000.0;
        }
        const cJSON *preview = cJSON_GetObjectItem(result, "preview");
        if (cJSON_IsObject(preview)) {
            sync_json_text(preview, "profile_name", pname, sizeof(pname));
            sync_json_text(preview, "mount_name", mname, sizeof(mname));
            sync_json_text(preview, "mount_epoch", mepoch, sizeof(mepoch));
            if (!sync_json_double(preview, "solve_age_seconds", &age)) {
                age = 0.0;
            }
            if (sync_json_double(preview, "camera_center_offset_deg", &offset)) {
                has_offset = true;
            }
            if (sync_json_double(preview, "mount_separation_deg", &separation)) {
                has_separation = true;
            }
        } else {
            sync_json_text(result, "profile_name", pname, sizeof(pname));
            sync_json_text(result, "mount_name", mname, sizeof(mname));
        }
        ready = cJSON_IsTrue(cJSON_GetObjectItem(result, "ready")) &&
                epoch_ok && finder_sync_valid_hex_id(intent) &&
                finder_sync_valid_solution_id(solution) &&
                sync_json_double(result, "ra_hours", &ra) &&
                sync_json_double(result, "dec_deg", &dec) &&
                expires_ms > 0.0;
    } else if (root != NULL) {
        const cJSON *err = cJSON_GetObjectItem(root, "error");
        if (cJSON_IsObject(err)) {
            sync_json_text(err, "message", msg, sizeof(msg));
            sync_json_text(err, "code", reason, sizeof(reason));
        }
    }
    if (!ready) {
        if (msg[0] == '\0' && resp != NULL) {
            const char *err = error_message_from(resp, msg, sizeof(msg));
            if (msg[0] == '\0' && err != NULL) {
                snprintf(msg, sizeof(msg), "%s", err);
            }
        }
        if (msg[0] == '\0') {
            snprintf(msg, sizeof(msg), "%s", FINDER_SYNC_UNAVAILABLE_TEXT);
        }
        if (reason[0] == '\0') {
            snprintf(reason, sizeof(reason), "%s",
                     link_err == ESP_OK ? "sync_unavailable" : "request_failed");
        }
    }
    if (root != NULL) {
        cJSON_Delete(root);
    }
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    (void)finder_sync_on_prepare_result(
        &g_sync_ctx, generation, ready, intent, solution, ra, dec,
        pname, mname, mepoch, age, expires_ms, offset, has_offset,
        separation, has_separation, msg, reason, esp_timer_get_time() / 1000);
    xSemaphoreGive(s_state_lock);
}

static void sync_cmd_start(void)
{
    if (s_state_lock == NULL) {
        return;
    }
    bool assist_busy = false;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    assist_busy = s_state.assist_active;
    bool can_start = finder_sync_can_start(&g_sync_ctx);
    if (assist_busy) {
        finder_sync_on_external_change(&g_sync_ctx, "solve_assist_active");
    }
    xSemaphoreGive(s_state_lock);
    if (assist_busy) {
        state_set_message("Wait for Solve Assist to finish");
        return;
    }
    if (!can_start) {
        state_set_message(FINDER_SYNC_UNCALIBRATED_TEXT);
        return;
    }
    uint8_t random_bytes[16];
    char operation_id[FINDER_SYNC_ID_BUF];
    esp_fill_random(random_bytes, sizeof(random_bytes));
    finder_sync_format_hex_id(operation_id, random_bytes);
    uint32_t gen = 0;
    bool started = false;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    started = finder_sync_begin_solve(&g_sync_ctx, operation_id,
                                      esp_timer_get_time() / 1000, &gen);
    xSemaphoreGive(s_state_lock);
    if (!started) {
        return;
    }
    /* One existing solve-only flow; never adjust exposure or Tracking. */
    s_overlay_epoch++;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    s_state.solving = true;
    s_state.overlay_valid = false;
    s_state.target_n = 0;
    s_state.solve_done_ms = 0;
    if (s_state.lock.active) {
        lock_clear_position_locked(&s_state.lock);
    }
    s_state.solution_state = SOLVE_VAL_SOLVING;
    s_state.validity_seen = true;
    s_state.solution_reason[0] = '\0';
    s_state.solution_age_known = false;
    s_state.field_motion_verified = false;
    strncpy(s_state.solve_text, "Solving...", sizeof(s_state.solve_text) - 1);
    xSemaphoreGive(s_state_lock);
    state_set_message("Solving...");
    static link_response_t resp;
    if (!resp_bind_command(&resp)) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        s_state.solving = false;
        s_state.solution_state = SOLVE_VAL_FAILED;
        (void)finder_sync_solve_finished(&g_sync_ctx, gen, false, false, NULL,
                                          esp_timer_get_time() / 1000, NULL);
        xSemaphoreGive(s_state_lock);
        state_set_message("Internal memory error");
        return;
    }
    char message[96] = "";
    if (gateway_command("annotation.identify.start", "{}", &resp,
                        SOLVE_START_TIMEOUT_MS)) {
        cJSON *root = cJSON_Parse(resp.body);
        const cJSON *result = root ? result_of(root) : NULL;
        const cJSON *job = result ? cJSON_GetObjectItem(result, "job_id") : NULL;
        if (cJSON_IsString(job) && job->valuestring != NULL) {
            snprintf(s_solve_job, sizeof(s_solve_job), "%s", job->valuestring);
        } else {
            s_solve_job[0] = '\0';
        }
        if (root != NULL) {
            cJSON_Delete(root);
        }
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        finder_sync_note_job(&g_sync_ctx, gen, s_solve_job);
        xSemaphoreGive(s_state_lock);
    } else {
        const char *err = error_message_from(&resp, message, sizeof(message));
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        s_state.solving = false;
        s_state.solution_state = SOLVE_VAL_FAILED;
        strncpy(s_state.solve_text, "Solve failed", sizeof(s_state.solve_text) - 1);
        s_state.solution_reason[0] = '\0';
        (void)finder_sync_solve_finished(&g_sync_ctx, gen, false, false, NULL,
                                          esp_timer_get_time() / 1000, NULL);
        xSemaphoreGive(s_state_lock);
        state_set_message(err);
    }
}

static void sync_after_solve_poll(void)
{
    if (s_state_lock == NULL) {
        return;
    }
    finder_sync_state_t st;
    uint32_t gen = 0;
    bool solving = false;
    bool fresh = false;
    bool failed = false;
    char solution[FINDER_SYNC_SOLUTION_BUF] = "";
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    st = g_sync_ctx.state;
    gen = g_sync_ctx.generation;
    solving = s_state.solving;
    fresh = s_state.validity_seen &&
            s_state.solution_state == SOLVE_VAL_FRESH;
    failed = s_state.validity_seen &&
             (s_state.solution_state == SOLVE_VAL_FAILED ||
              s_state.solution_state == SOLVE_VAL_STALE ||
              s_state.solution_state == SOLVE_VAL_UNKNOWN);
    snprintf(solution, sizeof(solution), "%s", s_state.solution_id);
    xSemaphoreGive(s_state_lock);
    if (st != FINDER_SYNC_STATE_SOLVING || solving) {
        return;
    }
    uint32_t prepare_gen = 0;
    bool moved = false;
    int64_t now_ms = esp_timer_get_time() / 1000;
    if (fresh) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        moved = finder_sync_solve_finished(&g_sync_ctx, gen, true, true,
                                           solution, now_ms, &prepare_gen);
        xSemaphoreGive(s_state_lock);
    } else if (failed) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        (void)finder_sync_solve_finished(&g_sync_ctx, gen, false, false, NULL,
                                          now_ms, NULL);
        xSemaphoreGive(s_state_lock);
        return;
    } else {
        return;
    }
    if (!moved) {
        return;
    }
    char operation_id[FINDER_SYNC_ID_BUF] = "";
    char solution_id[FINDER_SYNC_SOLUTION_BUF] = "";
    bool allowed = false;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    allowed = finder_sync_prepare_allowed(&g_sync_ctx, prepare_gen);
    if (allowed) {
        snprintf(operation_id, sizeof(operation_id), "%s",
                 g_sync_ctx.operation_id);
        snprintf(solution_id, sizeof(solution_id), "%s",
                 g_sync_ctx.solution_id);
    }
    xSemaphoreGive(s_state_lock);
    if (!allowed) {
        return;   /* STOP/cancel/link loss won the boundary */
    }
    char params[256];
    if (finder_sync_format_prepare_params(params, sizeof(params), solution_id,
                                          operation_id) == 0) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        (void)finder_sync_on_prepare_result(
            &g_sync_ctx, prepare_gen, false, NULL, NULL, 0.0, 0.0,
            NULL, NULL, NULL, 0.0, 0.0, 0.0, false, 0.0, false,
            FINDER_SYNC_UNAVAILABLE_TEXT, "invalid_params", now_ms);
        xSemaphoreGive(s_state_lock);
        return;
    }
    static link_response_t resp;
    if (!resp_bind_command(&resp)) {
        return;
    }
    esp_err_t link_err = ESP_OK;
    (void)gateway_command_result("finder.sync.prepare", params, &resp,
                                 16000, &link_err, NULL);
    sync_handle_prepare_response(prepare_gen, link_err, &resp);
}

static void sync_cmd_confirm(void)
{
    if (s_state_lock == NULL) {
        return;
    }
    char intent_id[FINDER_SYNC_ID_BUF] = "";
    char operation_id[FINDER_SYNC_ID_BUF] = "";
    uint32_t gen = 0;
    bool allowed = false;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    allowed = g_sync_ctx.state == FINDER_SYNC_STATE_CONFIRM_PENDING;
    if (allowed) {
        gen = g_sync_ctx.generation;
        snprintf(intent_id, sizeof(intent_id), "%s", g_sync_ctx.intent_id);
        snprintf(operation_id, sizeof(operation_id), "%s",
                 g_sync_ctx.operation_id);
    }
    xSemaphoreGive(s_state_lock);
    if (!allowed) {
        return;
    }
    char params[256];
    int64_t now_ms = esp_timer_get_time() / 1000;
    if (finder_sync_format_confirm_params(params, sizeof(params), intent_id,
                                          operation_id) == 0) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        (void)finder_sync_on_confirm_result(
            &g_sync_ctx, gen, false, false, false,
            FINDER_SYNC_UNAVAILABLE_TEXT, "invalid_params", now_ms);
        xSemaphoreGive(s_state_lock);
        return;
    }
    static link_response_t resp;
    if (!resp_bind_command(&resp)) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        (void)finder_sync_on_confirm_result(
            &g_sync_ctx, gen, false, false, true,
            FINDER_SYNC_UNCONFIRMED_TEXT, "internal_error", now_ms);
        xSemaphoreGive(s_state_lock);
        return;
    }
    esp_err_t link_err = ESP_OK;
    (void)gateway_command_result("finder.sync.confirm", params, &resp,
                                 16000, &link_err, NULL);
    bool ok = false, accepted = false, unconfirmed = false;
    char msg[FINDER_SYNC_TEXT_MAX] = "";
    char reason[FINDER_SYNC_REASON_MAX] = "";
    cJSON *root = NULL;
    if (link_err == ESP_OK && resp.body != NULL && resp.body[0] != '\0') {
        root = cJSON_Parse(resp.body);
    }
    if (root != NULL) {
        if (cJSON_IsTrue(cJSON_GetObjectItem(root, "ok"))) {
            const cJSON *result = result_of(root);
            if (result != NULL) {
                ok = true;
                accepted = cJSON_IsTrue(cJSON_GetObjectItem(result, "accepted"));
                unconfirmed = cJSON_IsTrue(
                    cJSON_GetObjectItem(result, "unconfirmed"));
                sync_json_text(result, "message", msg, sizeof(msg));
                sync_json_text(result, "reason", reason, sizeof(reason));
                if (!reason[0]) {
                    sync_json_text(result, "state", reason, sizeof(reason));
                }
            }
        } else {
            const cJSON *err = cJSON_GetObjectItem(root, "error");
            if (cJSON_IsObject(err)) {
                sync_json_text(err, "message", msg, sizeof(msg));
                sync_json_text(err, "code", reason, sizeof(reason));
            }
        }
    }
    if (link_err != ESP_OK) {
        ok = false;
        accepted = false;
        unconfirmed = true;
        if (!reason[0]) {
            snprintf(reason, sizeof(reason), "link_timeout");
        }
    } else if (root == NULL && !ok) {
        ok = false;
        accepted = false;
        unconfirmed = true;
        if (!reason[0]) {
            snprintf(reason, sizeof(reason), "response_unknown");
        }
    }
    if (!msg[0] && !unconfirmed) {
        snprintf(msg, sizeof(msg), "%s", FINDER_SYNC_UNAVAILABLE_TEXT);
    }
    if (root != NULL) {
        cJSON_Delete(root);
    }
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    (void)finder_sync_on_confirm_result(&g_sync_ctx, gen, ok, accepted,
                                        unconfirmed, msg, reason,
                                        esp_timer_get_time() / 1000);
    xSemaphoreGive(s_state_lock);
}

static void sync_cmd_cancel(void)
{
    if (s_state_lock == NULL) {
        return;
    }
    char intent_id[FINDER_SYNC_ID_BUF] = "";
    char operation_id[FINDER_SYNC_ID_BUF] = "";
    bool send = false;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    if (g_sync_ctx.state == FINDER_SYNC_STATE_CANCELLED &&
        finder_sync_valid_hex_id(g_sync_ctx.intent_id) &&
        finder_sync_valid_hex_id(g_sync_ctx.operation_id)) {
        snprintf(intent_id, sizeof(intent_id), "%s", g_sync_ctx.intent_id);
        snprintf(operation_id, sizeof(operation_id), "%s",
                 g_sync_ctx.operation_id);
        send = true;
        g_sync_ctx.intent_id[0] = '\0';
    }
    xSemaphoreGive(s_state_lock);
    if (!send) {
        return;
    }
    char params[256];
    if (finder_sync_format_cancel_params(params, sizeof(params), intent_id,
                                         operation_id) == 0) {
        return;
    }
    static link_response_t resp;
    if (resp_bind_command(&resp)) {
        (void)gateway_command("finder.sync.cancel", params, &resp, 5000);
    }
}
#endif

static void build_ui(void)
{
    const theme_palette_t *p = pal();
    lv_obj_t *scr = lv_screen_active();
    lv_obj_set_style_bg_color(scr, lv_color_hex(p->bg), LV_PART_MAIN);
    lv_obj_set_style_bg_opa(scr, LV_OPA_COVER, LV_PART_MAIN);
    lv_obj_remove_flag(scr, LV_OBJ_FLAG_SCROLLABLE);

    finder_tap_init(&g_tap, FINDER_DOUBLE_TAP_GAP_MS, FINDER_DOUBLE_TAP_DIST_PX);
    g_view_h = PREVIEW_H;
    g_immersive = false;
    g_preview_pause = false;

    /* top status bar: USB/Camera | EXP/GAIN | Solve + age */
    g_status_bar = lv_obj_create(scr);
    lv_obj_remove_style_all(g_status_bar);
    lv_obj_set_pos(g_status_bar, 0, 0);
    lv_obj_set_size(g_status_bar, SCREEN_W, STATUS_H);
    lv_obj_set_style_bg_color(g_status_bar, lv_color_hex(p->panel), 0);
    lv_obj_set_style_bg_opa(g_status_bar, LV_OPA_COVER, 0);
    g_status_left = make_label(g_status_bar, "linking...", 8, 18, LBL_INFO);
    lv_obj_set_style_text_font(g_status_left, &lv_font_montserrat_14, 0);
    lv_obj_set_width(g_status_left, 126);
    lv_label_set_long_mode(g_status_left, LV_LABEL_LONG_MODE_DOTS);
    g_exp_btn = make_button(g_status_bar, "EXP --", FINDER_EXP_BTN_X, FINDER_STATUS_BTN_Y,
                            FINDER_EXP_BTN_W, FINDER_STATUS_BTN_H, exp_open_cb);
    g_exp_btn_label = lv_obj_get_child(g_exp_btn, 0);
    lv_obj_set_style_text_font(g_exp_btn_label, &lv_font_montserrat_16, 0);
    g_gain_btn = make_button(g_status_bar, "GAIN --", FINDER_GAIN_BTN_X, FINDER_STATUS_BTN_Y,
                             FINDER_GAIN_BTN_W, FINDER_STATUS_BTN_H, gain_open_cb);
    g_gain_btn_label = lv_obj_get_child(g_gain_btn, 0);
    lv_obj_set_style_text_font(g_gain_btn_label, &lv_font_montserrat_16, 0);
    g_status_right = make_label(g_status_bar, "No solve", FINDER_SOLVE_TEXT_X, 17, LBL_ACCENT);
    /* Keep the solve/status text clear of the compact top-right STOP control
     * (FINDER_STOP_BTN_X .. +W) when the SIM STOP build is active. */
#if FINDER_SIM_STOP_ENABLED
    lv_obj_set_width(g_status_right, FINDER_STOP_BTN_X - FINDER_SOLVE_TEXT_X - 8);
#else
    lv_obj_set_width(g_status_right, SCREEN_W - FINDER_SOLVE_TEXT_X - 10);
#endif
    lv_obj_set_style_text_align(g_status_right, LV_TEXT_ALIGN_RIGHT, 0);
    lv_obj_set_style_text_font(g_status_right, &lv_font_montserrat_14, 0);

    /* image area: 720x540 (4:3) */
    g_preview = lv_obj_create(scr);
    lv_obj_remove_style_all(g_preview);
    lv_obj_set_pos(g_preview, 0, STATUS_H);
    lv_obj_set_size(g_preview, SCREEN_W, PREVIEW_H);
    lv_obj_set_style_bg_color(g_preview, lv_color_hex(0x000000), 0);
#if FINDER_SIM_STOP_ENABLED
    lv_obj_set_style_bg_opa(g_preview, LV_OPA_TRANSP, 0);
#else
    lv_obj_set_style_bg_opa(g_preview, LV_OPA_COVER, 0);
#endif
    lv_obj_remove_flag(g_preview, LV_OBJ_FLAG_SCROLLABLE);
    g_img = lv_image_create(g_preview);
    lv_obj_set_pos(g_img, 0, 0);
    lv_obj_add_flag(g_img, LV_OBJ_FLAG_HIDDEN);

    /* Phase 07R angular reticle rings: transparent custom-draw layer
     * between the image and crosshair/overlay/labels. */
    g_reticle_layer = lv_obj_create(g_preview);
    lv_obj_remove_style_all(g_reticle_layer);
    lv_obj_set_pos(g_reticle_layer, 0, 0);
    lv_obj_set_size(g_reticle_layer, SCREEN_W, PREVIEW_H);
    lv_obj_remove_flag(g_reticle_layer, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_remove_flag(g_reticle_layer, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_event_cb(g_reticle_layer, reticle_layer_draw_cb, LV_EVENT_DRAW_MAIN, NULL);

    /* Reticle: thin, theme-coloured, hollow centre; bound to optical-axis
     * image coordinates via finder_coords (Phase 04). Phase 06 calibration
     * only replaces the optical axis values, not these objects. */
    lv_obj_t *ret_objs[4] = {NULL, NULL, NULL, NULL};
    for (int i = 0; i < 4; i++) {
        ret_objs[i] = lv_obj_create(g_preview);
        lv_obj_remove_style_all(ret_objs[i]);
        lv_obj_set_style_bg_color(ret_objs[i], lv_color_hex(p->reticle), 0);
        lv_obj_set_style_bg_opa(ret_objs[i], LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(ret_objs[i], 0, 0);
        lv_obj_add_flag(ret_objs[i], LV_OBJ_FLAG_HIDDEN);
        lv_obj_remove_flag(ret_objs[i], LV_OBJ_FLAG_CLICKABLE);
    }
    g_ret_h1 = ret_objs[0];
    g_ret_h2 = ret_objs[1];
    g_ret_v1 = ret_objs[2];
    g_ret_v2 = ret_objs[3];

    /* Phase 06 calibration candidate marker (accent colour, shown only in
     * explicit calibration mode; separate from the saved-axis reticle). */
    g_cal_ring = lv_obj_create(g_preview);
    lv_obj_remove_style_all(g_cal_ring);
    lv_obj_set_style_bg_opa(g_cal_ring, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(g_cal_ring, 3, 0);
    lv_obj_set_style_border_color(g_cal_ring, lv_color_hex(p->accent), 0);
    lv_obj_set_style_radius(g_cal_ring, LV_RADIUS_CIRCLE, 0);
    lv_obj_add_flag(g_cal_ring, LV_OBJ_FLAG_HIDDEN);
    lv_obj_remove_flag(g_cal_ring, LV_OBJ_FLAG_CLICKABLE);
    g_cal_dot = lv_obj_create(g_preview);
    lv_obj_remove_style_all(g_cal_dot);
    lv_obj_set_size(g_cal_dot, 8, 8);
    lv_obj_set_style_bg_color(g_cal_dot, lv_color_hex(p->accent), 0);
    lv_obj_set_style_bg_opa(g_cal_dot, LV_OPA_COVER, 0);
    lv_obj_set_style_radius(g_cal_dot, LV_RADIUS_CIRCLE, 0);
    lv_obj_add_flag(g_cal_dot, LV_OBJ_FLAG_HIDDEN);
    lv_obj_remove_flag(g_cal_dot, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_t *cal_arms[4] = {NULL, NULL, NULL, NULL};
    for (int i = 0; i < 4; i++) {
        cal_arms[i] = lv_obj_create(g_preview);
        lv_obj_remove_style_all(cal_arms[i]);
        lv_obj_set_style_bg_color(cal_arms[i], lv_color_hex(p->accent), 0);
        lv_obj_set_style_bg_opa(cal_arms[i], LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(cal_arms[i], 0, 0);
        lv_obj_add_flag(cal_arms[i], LV_OBJ_FLAG_HIDDEN);
        lv_obj_remove_flag(cal_arms[i], LV_OBJ_FLAG_CLICKABLE);
    }
    g_cal_h1 = cal_arms[0];
    g_cal_h2 = cal_arms[1];
    g_cal_v1 = cal_arms[2];
    g_cal_v2 = cal_arms[3];

    for (int i = 0; i < MAX_TARGETS; i++) {
        g_dots[i] = lv_obj_create(g_preview);
        lv_obj_remove_style_all(g_dots[i]);
        lv_obj_set_size(g_dots[i], OVERLAY_MARKER_SIZE, OVERLAY_MARKER_SIZE);
        lv_obj_set_style_radius(g_dots[i], LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_border_width(g_dots[i], OVERLAY_MARKER_BORDER, 0);
        lv_obj_set_style_border_color(g_dots[i], lv_color_hex(p->overlay), 0);
        lv_obj_set_style_bg_opa(g_dots[i], LV_OPA_TRANSP, 0);
        lv_obj_add_flag(g_dots[i], LV_OBJ_FLAG_HIDDEN);
        lv_obj_remove_flag(g_dots[i], LV_OBJ_FLAG_CLICKABLE);

        g_labels[i] = lv_label_create(g_preview);
        lv_label_set_text(g_labels[i], "");
        lv_obj_set_style_text_color(g_labels[i], lv_color_hex(p->overlay), 0);
        lv_obj_set_style_text_font(g_labels[i], &lv_font_montserrat_14, 0);
        lv_obj_add_flag(g_labels[i], LV_OBJ_FLAG_HIDDEN);
        lv_obj_remove_flag(g_labels[i], LV_OBJ_FLAG_CLICKABLE);
    }

    /* Phase 07R ring diameter labels, scale/feedback hint, and compact
     * preview RETICLE chip (not a fourth permanent Dock button). */
    for (int i = 0; i < FINDER_RETICLE_MAX_RINGS; i++) {
        g_ring_labels[i] = lv_label_create(g_preview);
        lv_label_set_text(g_ring_labels[i], "");
        lv_obj_set_style_text_font(g_ring_labels[i], &lv_font_montserrat_14, 0);
        lv_obj_set_style_text_color(g_ring_labels[i], lv_color_hex(p->ring), 0);
        lv_obj_set_style_bg_color(g_ring_labels[i], lv_color_hex(0x000000), 0);
        lv_obj_set_style_bg_opa(g_ring_labels[i], 140, 0);
        lv_obj_set_style_pad_all(g_ring_labels[i], 1, 0);
        lv_obj_add_flag(g_ring_labels[i], LV_OBJ_FLAG_HIDDEN);
        lv_obj_remove_flag(g_ring_labels[i], LV_OBJ_FLAG_CLICKABLE);
    }
    /* Phase 08 locked-target highlight: thin hollow circle + four corner
     * brackets + short name label; hollow centre, no fill, no animation. */
    g_lock_circle = lv_obj_create(g_preview);
    lv_obj_remove_style_all(g_lock_circle);
    lv_obj_set_style_bg_opa(g_lock_circle, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(g_lock_circle, 2, 0);
    lv_obj_set_style_border_color(g_lock_circle, lv_color_hex(p->info), 0);
    lv_obj_set_style_radius(g_lock_circle, LV_RADIUS_CIRCLE, 0);
    lv_obj_add_flag(g_lock_circle, LV_OBJ_FLAG_HIDDEN);
    lv_obj_remove_flag(g_lock_circle, LV_OBJ_FLAG_CLICKABLE);
    for (int i = 0; i < 8; i++) {
        g_lock_arms[i] = lv_obj_create(g_preview);
        lv_obj_remove_style_all(g_lock_arms[i]);
        lv_obj_set_style_bg_color(g_lock_arms[i], lv_color_hex(p->info), 0);
        lv_obj_set_style_bg_opa(g_lock_arms[i], LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(g_lock_arms[i], 0, 0);
        lv_obj_add_flag(g_lock_arms[i], LV_OBJ_FLAG_HIDDEN);
        lv_obj_remove_flag(g_lock_arms[i], LV_OBJ_FLAG_CLICKABLE);
    }
    g_lock_label = lv_label_create(g_preview);
    lv_label_set_text(g_lock_label, "");
    lv_obj_set_style_text_font(g_lock_label, &lv_font_montserrat_14, 0);
    lv_obj_set_style_text_color(g_lock_label, lv_color_hex(p->info), 0);
    lv_obj_set_style_bg_color(g_lock_label, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_lock_label, 190, 0);
    lv_obj_set_style_radius(g_lock_label, 4, 0);
    lv_obj_set_style_pad_all(g_lock_label, 2, 0);
    lv_obj_add_flag(g_lock_label, LV_OBJ_FLAG_HIDDEN);
    lv_obj_remove_flag(g_lock_label, LV_OBJ_FLAG_CLICKABLE);

    g_reticle_hint_label = lv_label_create(g_preview);
    lv_label_set_text(g_reticle_hint_label, "");
    lv_obj_set_pos(g_reticle_hint_label, (SCREEN_W - FINDER_RETICLE_HINT_W) / 2,
                   FINDER_RETICLE_BTN_Y);
    lv_obj_set_width(g_reticle_hint_label, FINDER_RETICLE_HINT_W);
    lv_obj_set_style_text_align(g_reticle_hint_label, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_set_style_text_font(g_reticle_hint_label, &lv_font_montserrat_14, 0);
    lv_obj_set_style_text_color(g_reticle_hint_label, lv_color_hex(p->ring), 0);
    lv_obj_set_style_bg_color(g_reticle_hint_label, lv_color_hex(0x000000), 0);
    lv_obj_set_style_bg_opa(g_reticle_hint_label, 150, 0);
    lv_obj_set_style_pad_all(g_reticle_hint_label, 2, 0);
    lv_obj_add_flag(g_reticle_hint_label, LV_OBJ_FLAG_HIDDEN);
    lv_obj_remove_flag(g_reticle_hint_label, LV_OBJ_FLAG_CLICKABLE);

    g_reticle_btn = make_button(g_preview, "RETICLE", FINDER_RETICLE_BTN_X,
                                FINDER_RETICLE_BTN_Y, FINDER_RETICLE_BTN_W,
                                FINDER_RETICLE_BTN_H, reticle_cycle_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_reticle_btn, 0),
                               &lv_font_montserrat_16, 0);
    lv_obj_set_style_bg_opa(g_reticle_btn, 170, 0);

    /* Compact locked-target line; hidden while nothing is locked. */
    g_lock_chip = make_button(g_preview, "", FINDER_LOCK_CHIP_X, 0, 120,
                              FINDER_LOCK_CHIP_H, target_lock_chip_cb);
    lv_obj_t *chip_lbl = lv_obj_get_child(g_lock_chip, 0);
    lv_obj_set_style_text_font(chip_lbl, &lv_font_montserrat_14, 0);
    lv_obj_set_style_bg_opa(g_lock_chip, 200, 0);
    lv_obj_set_style_radius(g_lock_chip, 6, 0);
    lv_obj_add_flag(g_lock_chip, LV_OBJ_FLAG_HIDDEN);

    /* zoom buttons (hidden in immersive mode) */
    g_zoom_in_btn = make_button(g_preview, "+", FINDER_ZOOM_BTN_X, FINDER_ZOOM_BTN_IN_Y,
                                FINDER_ZOOM_BTN_SIZE, FINDER_ZOOM_BTN_SIZE, zoom_in_cb);
    g_zoom_out_btn = make_button(g_preview, "-", FINDER_ZOOM_BTN_X, FINDER_ZOOM_BTN_OUT_Y,
                                 FINDER_ZOOM_BTN_SIZE, FINDER_ZOOM_BTN_SIZE, zoom_out_cb);
    lv_obj_set_style_bg_opa(g_zoom_in_btn, 200, 0);
    lv_obj_set_style_bg_opa(g_zoom_out_btn, 200, 0);

    /* bottom dock: one row of large buttons + one compact feedback line */
    g_dock = lv_obj_create(scr);
    lv_obj_remove_style_all(g_dock);
#if FINDER_SIM_STOP_ENABLED
    /* SIM: the dock container is the shifted 720x636 page (y 84..720); the
     * status bar strip (y 0..52 inside) is its top row. */
    lv_obj_set_pos(g_dock, 0, FINDER_STOP_SHIFT_Y);
    lv_obj_set_size(g_dock, SCREEN_W, SCREEN_H - FINDER_STOP_SHIFT_Y);
#else
    lv_obj_set_pos(g_dock, 0, DOCK_Y);
    lv_obj_set_size(g_dock, SCREEN_W, SCREEN_H - DOCK_Y);
#endif
    lv_obj_set_style_bg_color(g_dock, lv_color_hex(p->bg), 0);
    lv_obj_set_style_bg_opa(g_dock, LV_OPA_COVER, 0);
    lv_obj_remove_flag(g_dock, LV_OBJ_FLAG_SCROLLABLE);

    g_solve_btn = make_button(g_dock, "Solve", 8, FINDER_MAIN_BTN_Y, 229, FINDER_MAIN_BTN_H, solve_click_cb);
    lv_obj_add_event_cb(g_solve_btn, solve_click_cb, LV_EVENT_PRESSED, NULL);
    lv_obj_add_event_cb(g_solve_btn, solve_click_cb, LV_EVENT_LONG_PRESSED, NULL);
    g_solve_btn_label = lv_obj_get_child(g_solve_btn, 0);
    lv_obj_set_style_text_font(g_solve_btn_label, &lv_font_montserrat_20, 0);
    g_overlay_btn = make_button(g_dock, "Overlay", 245, FINDER_MAIN_BTN_Y, 229, FINDER_MAIN_BTN_H, overlay_click_cb);
    g_overlay_btn_label = lv_obj_get_child(g_overlay_btn, 0);
    lv_obj_set_style_text_font(g_overlay_btn_label, &lv_font_montserrat_20, 0);
    g_settings_btn = make_button(g_dock, "Settings", 482, FINDER_MAIN_BTN_Y, 230, FINDER_MAIN_BTN_H, settings_open_cb);
    lv_obj_set_style_text_font(lv_obj_get_child(g_settings_btn, 0), &lv_font_montserrat_20, 0);

    g_message_label = make_label(g_dock, "USB: starting", 12, FINDER_FEEDBACK_Y, LBL_DIM);
    lv_obj_set_size(g_message_label, SCREEN_W - 24, 30);
    lv_obj_set_style_text_font(g_message_label, &lv_font_montserrat_14, 0);
    lv_label_set_long_mode(g_message_label, LV_LABEL_LONG_MODE_DOTS);

    build_calibration_controls(g_dock);
    build_settings_modal(scr);
    build_alignment_modal(scr);
    build_view_modal(scr);
    build_overlay_modal(scr);
    build_param_modal(scr);
    build_target_modal(scr);
    build_solve_assist_modal(scr);
    build_sys_status_modal(scr);
    build_camera_ui(scr);
#if FINDER_SIM_STOP_ENABLED
    build_sync_ui(scr);
#endif
    lv_indev_t *indev = bsp_display_get_input_dev();
    if (indev != NULL) {
        lv_indev_set_long_press_time(indev, FINDER_ASSIST_LONG_PRESS_MS);
    }
    build_sleep_overlay();
#if FINDER_SIM_STOP_ENABLED
    build_stop_controls();
#endif
    refresh_modal_ui();
    refresh_param_ui();
}

static const char *solution_state_name(uint8_t state)
{
    switch (state) {
    case SOLVE_VAL_FRESH: return "FRESH";
    case SOLVE_VAL_STALE: return "STALE";
    case SOLVE_VAL_UNKNOWN: return "UNKNOWN";
    case SOLVE_VAL_SOLVING: return "SOLVING";
    case SOLVE_VAL_FAILED: return "FAILED";
    default: return "NO_SOLUTION";
    }
}

static void ret_place(lv_obj_t *obj, int x, int y, int w, int h, bool show)
{
    if (obj == NULL) {
        return;
    }
    bool hidden = lv_obj_has_flag(obj, LV_OBJ_FLAG_HIDDEN);
    if (!show) {
        if (!hidden) {
            lv_obj_add_flag(obj, LV_OBJ_FLAG_HIDDEN);
        }
        return;
    }
    if (w < 1) w = 1;
    if (h < 1) h = 1;
    lv_obj_set_pos(obj, x, y);
    lv_obj_set_size(obj, w, h);
    if (hidden) {
        lv_obj_remove_flag(obj, LV_OBJ_FLAG_HIDDEN);
    }
}

/* ---- Phase 07R: fixed angular reticle rings / center marker ------------- */

typedef struct {
    uint8_t mode;
    uint8_t scale_state;
    uint8_t scale_estimated;
    float scale_arcsec;
    float axis_x, axis_y;
    float frame_w, frame_h;
    float img_w, img_h;
    float view_x, view_y, view_w, view_h;
    float zoom, pan_x, pan_y;
    float tr_scale, tr_img_left, tr_img_top;
    uint8_t rot;
    uint8_t flip_h, flip_v;
    uint8_t lock_marker_visible;
    uint8_t lock_label_visible;
    int lock_mx_local, lock_my_local;
    int lock_lx_local, lock_ly_local, lock_lw, lock_lh;
} ring_geo_key_t;

static ring_geo_key_t g_ring_geo_key;
static bool g_ring_geo_valid = false;
static lv_area_t g_ring_dirty_local;
static bool g_ring_dirty_valid = false;
static uint8_t g_ring_label_color_state[FINDER_RETICLE_MAX_RINGS] = {255, 255, 255};

/* Invalidate only the union of the previous and new ring line bounding boxes
 * instead of the whole 720x540 transparent layer on every mode/zoom step. */
static void ring_layer_invalidate_bbox(bool have_new, const lv_area_t *new_box)
{
    if (g_reticle_layer == NULL) {
        g_ring_dirty_valid = have_new;
        if (have_new) g_ring_dirty_local = *new_box;
        return;
    }
    lv_area_t union_box;
    bool have_union = false;
    if (g_ring_dirty_valid) {
        union_box = g_ring_dirty_local;
        have_union = true;
    }
    if (have_new) {
        if (!have_union) {
            union_box = *new_box;
            have_union = true;
        } else {
            union_box.x1 = union_box.x1 < new_box->x1 ? union_box.x1 : new_box->x1;
            union_box.y1 = union_box.y1 < new_box->y1 ? union_box.y1 : new_box->y1;
            union_box.x2 = union_box.x2 > new_box->x2 ? union_box.x2 : new_box->x2;
            union_box.y2 = union_box.y2 > new_box->y2 ? union_box.y2 : new_box->y2;
        }
    }
    if (have_union) {
        /* 2 px line width + skew-line mask margin (up to 3 px). */
        union_box.x1 -= 4;
        union_box.y1 -= 4;
        union_box.x2 += 4;
        union_box.y2 += 4;
        lv_area_t layer_area;
        lv_obj_get_coords(g_reticle_layer, &layer_area);
        lv_area_t screen_box;
        screen_box.x1 = layer_area.x1 + union_box.x1;
        screen_box.y1 = layer_area.y1 + union_box.y1;
        screen_box.x2 = layer_area.x1 + union_box.x2;
        screen_box.y2 = layer_area.y1 + union_box.y2;
        lv_obj_invalidate_area(g_reticle_layer, &screen_box);
    }
    if (have_new) {
        g_ring_dirty_local = *new_box;
        g_ring_dirty_valid = true;
    } else {
        g_ring_dirty_valid = false;
    }
}

static void ring_labels_hide_all(void)
{
    for (int i = 0; i < FINDER_RETICLE_MAX_RINGS; i++) {
        if (g_ring_labels[i] != NULL &&
            !lv_obj_has_flag(g_ring_labels[i], LV_OBJ_FLAG_HIDDEN)) {
            lv_obj_add_flag(g_ring_labels[i], LV_OBJ_FLAG_HIDDEN);
        }
    }
}

static void ring_geometry_clear(void)
{
    bool had = g_ring_segment_count > 0 || g_ring_dirty_valid;
    g_ring_segment_count = 0;
    g_ring_estimated = false;
    g_ring_geo_valid = false;
    ring_labels_hide_all();
    if (had) {
        ring_layer_invalidate_bbox(false, NULL);
    }
}

static bool ring_geo_key_equal(const ring_geo_key_t *a, const ring_geo_key_t *b)
{
    return memcmp(a, b, sizeof(*a)) == 0;
}

static void ring_geometry_compute(uint8_t mode, const angular_scale_t *scale,
                                  const finder_view_t *view, const finder_transform_t *tr)
{
    bool had_segments = g_ring_segment_count > 0;
    g_ring_segment_count = 0;
    g_ring_estimated = scale->state == ANG_SCALE_ESTIMATED;
    int ring_n = 0;
    const finder_reticle_ring_spec_t *specs = finder_reticle_ring_specs(mode, &ring_n);
    if (specs == NULL || ring_n <= 0 || ring_n > FINDER_RETICLE_MAX_RINGS ||
        scale->pixel_scale_arcsec <= 0.0f) {
        ring_labels_hide_all();
        if (had_segments) {
            ring_layer_invalidate_bbox(false, NULL);
        }
        return;
    }
    float ax = 0.0f, ay = 0.0f;
    finder_coords_optical_axis(view, &ax, &ay);
    static float fx[FINDER_RETICLE_RING_POINTS];
    static float fy[FINDER_RETICLE_RING_POINTS];
    int placed[FINDER_RETICLE_MAX_RINGS][4];
    int placed_n = 0;

    float ix0 = tr->img_left - view->view_x;
    float iy0 = tr->img_top - view->view_y;
    float ix1 = ix0 + view->img_w * tr->scale;
    float iy1 = iy0 + view->img_h * tr->scale;
    float vx0 = ix0 > 0.0f ? ix0 : 0.0f;
    float vy0 = iy0 > 0.0f ? iy0 : 0.0f;
    float vx1 = ix1 < view->view_w ? ix1 : view->view_w;
    float vy1 = iy1 < view->view_h ? iy1 : view->view_h;
    int vx0i = (int)ceilf(vx0), vy0i = (int)ceilf(vy0);
    int vx1i = (int)floorf(vx1), vy1i = (int)floorf(vy1);

    for (int r = 0; r < ring_n; r++) {
        float radius_px = finder_reticle_radius_px(specs[r].diameter_deg,
                                                   scale->pixel_scale_arcsec);
        int samples = finder_reticle_sample_count(radius_px);
        if (samples > FINDER_RETICLE_RING_POINTS) {
            samples = FINDER_RETICLE_RING_POINTS;
        }
        int pn = finder_reticle_circle_points(ax, ay, radius_px,
                                              samples, fx, fy,
                                              FINDER_RETICLE_RING_POINTS);
        bool vis = false, exceeds = false;
        int avail = FINDER_RETICLE_MAX_SEGMENTS - g_ring_segment_count;
        int n = 0;
        if (pn >= 3 && avail >= 3) {
            n = finder_fov_polyline_to_screen(
                view, tr, fx, fy, pn,
                g_ring_segments + g_ring_segment_count, avail, &vis, &exceeds);
        }
        (void)exceeds;
        if (n > 0) {
            g_ring_segment_count += n;
        }
        lv_obj_t *lbl = g_ring_labels[r];
        if (lbl == NULL) {
            continue;
        }
        if (n <= 0 || !vis) {
            lv_obj_add_flag(lbl, LV_OBJ_FLAG_HIDDEN);
            continue;
        }
        /* Small diameter label near the ring's upper-right arc.  Lower-
         * priority (outer) labels hide when they overlap an earlier label or
         * leave the visible image area. */
        float lfx = ax + radius_px * 0.70710678f;
        float lfy = ay - radius_px * 0.70710678f;
        float sx = 0.0f, sy = 0.0f;
        bool anchor_ok = finder_coords_frame_to_screen(view, tr, lfx, lfy, &sx, &sy);
        int lw = (int)(strlen(specs[r].label) * 9 + 8);
        int lh = 20;
        int px = 0, py = 0;
        bool inside = anchor_ok &&
                      finder_reticle_label_box((int)lroundf(sx - view->view_x),
                                               (int)lroundf(sy - view->view_y),
                                               lw, lh, vx0i, vy0i, vx1i, vy1i,
                                               (int)view->view_w,
                                               (int)view->view_h, &px, &py);
        bool overlap = false;
        if (inside) {
            for (int k = 0; k < placed_n; k++) {
                if (finder_reticle_rects_overlap(px, py, lw, lh,
                                                 placed[k][0], placed[k][1],
                                                 placed[k][2] - placed[k][0],
                                                 placed[k][3] - placed[k][1])) {
                    overlap = true;
                    break;
                }
            }
            /* Locked target highlight is highest priority: ring labels yield
             * to its bracket/label instead of drawing over it. */
            if (!overlap && g_lock_geom.marker_visible) {
                int mx = (int)lroundf(g_lock_geom.marker_sx - view->view_x);
                int my = (int)lroundf(g_lock_geom.marker_sy - view->view_y);
                int half = FINDER_LOCK_BRACKET_HALF_PX + 2;
                if (finder_reticle_rects_overlap(px, py, lw, lh,
                                                 mx - half, my - half,
                                                 half * 2, half * 2)) {
                    overlap = true;
                }
            }
            if (!overlap && g_lock_geom.marker_visible && g_lock_geom.label_visible) {
                int lx = g_lock_geom.label_sx - (int)lroundf(view->view_x);
                int ly = g_lock_geom.label_sy - (int)lroundf(view->view_y);
                if (finder_reticle_rects_overlap(px, py, lw, lh, lx, ly,
                                                 g_lock_geom.label_w,
                                                 g_lock_geom.label_h)) {
                    overlap = true;
                }
            }
        }
        if (!inside || overlap) {
            lv_obj_add_flag(lbl, LV_OBJ_FLAG_HIDDEN);
            continue;
        }
        placed[placed_n][0] = px;
        placed[placed_n][1] = py;
        placed[placed_n][2] = px + lw;
        placed[placed_n][3] = py + lh;
        placed_n++;
        const theme_palette_t *c = pal();
        const char *cur = lv_label_get_text(lbl);
        if (cur == NULL || strcmp(cur, specs[r].label) != 0) {
            lv_label_set_text(lbl, specs[r].label);
        }
        lv_obj_set_pos(lbl, px, py);
        uint8_t color_state = g_ring_estimated ? 1u : 0u;
        if (g_ring_label_color_state[r] != color_state) {
            g_ring_label_color_state[r] = color_state;
            lv_obj_set_style_text_color(lbl,
                lv_color_hex(g_ring_estimated ? c->accent : c->ring), 0);
        }
        lv_obj_remove_flag(lbl, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_ring_segment_count > 0) {
        lv_area_t box;
        box.x1 = (int32_t)lroundf(g_ring_segments[0].x1);
        box.y1 = (int32_t)lroundf(g_ring_segments[0].y1);
        box.x2 = box.x1;
        box.y2 = box.y1;
        for (int i = 0; i < g_ring_segment_count; i++) {
            int32_t xs[2] = {(int32_t)lroundf(g_ring_segments[i].x1),
                             (int32_t)lroundf(g_ring_segments[i].x2)};
            int32_t ys[2] = {(int32_t)lroundf(g_ring_segments[i].y1),
                             (int32_t)lroundf(g_ring_segments[i].y2)};
            for (int k = 0; k < 2; k++) {
                if (xs[k] < box.x1) box.x1 = xs[k];
                if (xs[k] > box.x2) box.x2 = xs[k];
                if (ys[k] < box.y1) box.y1 = ys[k];
                if (ys[k] > box.y2) box.y2 = ys[k];
            }
        }
        ring_layer_invalidate_bbox(true, &box);
    } else {
        ring_layer_invalidate_bbox(false, NULL);
    }
}

static void refresh_reticle_hint(const app_state_t *snap, uint8_t mode)
{
    if (g_reticle_hint_label == NULL) {
        return;
    }
    const char *text = NULL;
    uint8_t color_role = LBL_DIM;
    if (!g_calibrating && snap != NULL && mode != FINDER_PREFS_RETICLE_OFF) {
        if ((int32_t)(lv_tick_get() - g_reticle_feedback_until_tick) < 0 &&
            g_reticle_feedback[0] != '\0') {
            text = g_reticle_feedback;
            color_role = LBL_ACCENT;
        } else if (mode == FINDER_PREFS_RETICLE_TELRAD ||
                   mode == FINDER_PREFS_RETICLE_PRECISION) {
            const angular_scale_t *sc = &snap->angular_scale;
            if (!sc->parsed || !sc->available) {
                bool unavailable = sc->parsed &&
                    (strcmp(sc->reason, "camera_unavailable") == 0 ||
                     strcmp(sc->reason, "recalibration_required") == 0 ||
                     strcmp(sc->reason, "confirmation_required") == 0 ||
                     strcmp(sc->reason, "wcs_unavailable") == 0 ||
                     strcmp(sc->reason, "provider_cannot_map") == 0 ||
                     strcmp(sc->reason, "invalid_response") == 0);
                text = unavailable ? "Scale unavailable" : "Solve for scale";
                color_role = LBL_BAD;
            } else if (sc->state == ANG_SCALE_ESTIMATED) {
                text = "Estimated scale";
                color_role = LBL_ACCENT;
            }
        }
    }
    static char last_text[48] = "";
    static uint8_t last_role = 255;
    static uint8_t last_theme = 255;
    if (text == NULL || text[0] == '\0') {
        if (!lv_obj_has_flag(g_reticle_hint_label, LV_OBJ_FLAG_HIDDEN)) {
            lv_obj_add_flag(g_reticle_hint_label, LV_OBJ_FLAG_HIDDEN);
        }
        last_text[0] = '\0';
        last_role = 255;
        return;
    }
    bool changed = strcmp(last_text, text) != 0 || last_role != color_role ||
                   last_theme != g_theme;
    if (changed) {
        snprintf(last_text, sizeof(last_text), "%s", text);
        last_role = color_role;
        last_theme = g_theme;
        lv_label_set_text(g_reticle_hint_label, text);
        lv_obj_set_style_text_color(g_reticle_hint_label,
                                    lv_color_hex(role_color(color_role)), 0);
    }
    if (lv_obj_has_flag(g_reticle_hint_label, LV_OBJ_FLAG_HIDDEN)) {
        lv_obj_remove_flag(g_reticle_hint_label, LV_OBJ_FLAG_HIDDEN);
    }
}

static void ret_place_arms(int cx, int cy, int gap, int arm)
{
    const int t = RETICLE_THICKNESS;
    /* Centre stays empty: arms start at +/-gap from the optical axis. */
    ret_place(g_ret_h1, cx - gap - arm, cy - t / 2, arm, t, true);
    ret_place(g_ret_h2, cx + gap, cy - t / 2, arm, t, true);
    ret_place(g_ret_v1, cx - t / 2, cy - gap - arm, t, arm, true);
    ret_place(g_ret_v2, cx - t / 2, cy + gap, t, arm, true);
}

/* Reticle/rings are bound to the Phase 06 optical-axis frame coordinate
 * (image centre until calibrated) and follow the unified finder_coords
 * orientation/zoom/pan transform. */
static void ret_place_arms_hide(void)
{
    ret_place(g_ret_h1, 0, 0, 1, 1, false);
    ret_place(g_ret_h2, 0, 0, 1, 1, false);
    ret_place(g_ret_v1, 0, 0, 1, 1, false);
    ret_place(g_ret_v2, 0, 0, 1, 1, false);
}

static void refresh_reticle_ui(uint8_t mode, const app_state_t *snap,
                               const finder_view_t *view,
                               const finder_transform_t *tr)
{
    if (g_calibrating) {
        ring_geometry_clear();
        ret_place_arms_hide();
        refresh_reticle_hint(snap, mode);
        return;
    }
    if (mode == FINDER_PREFS_RETICLE_OFF || view == NULL || tr == NULL || !tr->valid) {
        ring_geometry_clear();
        ret_place_arms_hide();
        refresh_reticle_hint(snap, mode);
        return;
    }
    float ax = 0.0f, ay = 0.0f;
    finder_coords_optical_axis(view, &ax, &ay);
    float sx = 0.0f, sy = 0.0f;
    bool center_visible = finder_coords_frame_to_screen(view, tr, ax, ay, &sx, &sy);
    float lx = sx - view->view_x;
    float ly = sy - view->view_y;
    if (!center_visible || lx < 0.0f || lx > view->view_w ||
        ly < 0.0f || ly > view->view_h) {
        center_visible = false;
    }
    int cx = (int)lroundf(lx);
    int cy = (int)lroundf(ly);

    bool ring_mode = mode == FINDER_PREFS_RETICLE_TELRAD ||
                     mode == FINDER_PREFS_RETICLE_PRECISION;
    bool have_scale = snap != NULL && snap->angular_scale.parsed &&
                      snap->angular_scale.available &&
                      snap->angular_scale.pixel_scale_arcsec > 0.0f &&
                      snap->angular_scale.state != ANG_SCALE_UNKNOWN;
    if (ring_mode && have_scale) {
        ring_geo_key_t key;
        memset(&key, 0, sizeof(key));
        key.mode = mode;
        key.scale_state = snap->angular_scale.state;
        key.scale_estimated = snap->angular_scale.estimated ? 1u : 0u;
        key.scale_arcsec = snap->angular_scale.pixel_scale_arcsec;
        key.axis_x = ax;
        key.axis_y = ay;
        key.frame_w = view->frame_w;
        key.frame_h = view->frame_h;
        key.img_w = view->img_w;
        key.img_h = view->img_h;
        key.view_x = view->view_x;
        key.view_y = view->view_y;
        key.view_w = view->view_w;
        key.view_h = view->view_h;
        key.zoom = view->zoom;
        key.pan_x = view->pan_x;
        key.pan_y = view->pan_y;
        key.tr_scale = tr->scale;
        key.tr_img_left = tr->img_left;
        key.tr_img_top = tr->img_top;
        key.rot = view->orientation_rotation;
        key.flip_h = view->orientation_flip_h ? 1u : 0u;
        key.flip_v = view->orientation_flip_v ? 1u : 0u;
        key.lock_marker_visible = g_lock_geom.marker_visible ? 1u : 0u;
        key.lock_label_visible = g_lock_geom.label_visible ? 1u : 0u;
        if (g_lock_geom.marker_visible) {
            key.lock_mx_local = (int)lroundf(g_lock_geom.marker_sx - view->view_x);
            key.lock_my_local = (int)lroundf(g_lock_geom.marker_sy - view->view_y);
        }
        if (g_lock_geom.label_visible) {
            key.lock_lx_local = g_lock_geom.label_sx - (int)lroundf(view->view_x);
            key.lock_ly_local = g_lock_geom.label_sy - (int)lroundf(view->view_y);
            key.lock_lw = g_lock_geom.label_w;
            key.lock_lh = g_lock_geom.label_h;
        }
        if (!g_ring_geo_valid || !ring_geo_key_equal(&key, &g_ring_geo_key)) {
            g_ring_geo_key = key;
            ring_geometry_compute(mode, &snap->angular_scale, view, tr);
            g_ring_geo_valid = true;
        }
        if (center_visible) {
            ret_place_arms(cx, cy, RETICLE_CENTER_GAP, RETICLE_CENTER_ARM);
        } else {
            ret_place_arms_hide();
        }
    } else {
        ring_geometry_clear();
        if (center_visible) {
            ret_place_arms(cx, cy, RETICLE_CROSS_GAP, RETICLE_CROSS_ARM);
        } else {
            ret_place_arms_hide();
        }
    }
    refresh_reticle_hint(snap, mode);
}

static void freshness_copy(finder_freshness_t *out)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    *out = s_freshness;
    xSemaphoreGive(s_state_lock);
    int64_t lx = usb_link_last_rx_ms();
    if (lx > out->last_usb_rx_ms) {
        out->last_usb_rx_ms = lx;
    }
}

static void refresh_about_status(const app_state_t *snap,
                                 const finder_freshness_t *fresh,
                                 bool link_paired)
{
    if (g_about_preview_label == NULL || g_about_solve_label == NULL) {
        return;
    }
    int64_t now_ms = esp_timer_get_time() / 1000;
    finder_preview_state_t ps = finder_freshness_classify(fresh, now_ms, link_paired);
    char preview_line[160];
    int used = snprintf(preview_line, sizeof(preview_line), "Preview: %s",
                        finder_freshness_name(ps));
    if (fresh->exposure_known && fresh->exposure_ms > 0.0f &&
        used > 0 && used < (int)sizeof(preview_line)) {
        used += snprintf(preview_line + used, sizeof(preview_line) - (size_t)used,
                         " | exposure %.0f ms", (double)fresh->exposure_ms);
    }
    if (fresh->host_age_known && used > 0 && used < (int)sizeof(preview_line)) {
        snprintf(preview_line + used, sizeof(preview_line) - (size_t)used,
                 " | PC frame age %lld ms", (long long)fresh->host_frame_age_ms);
    }
    lv_label_set_text(g_about_preview_label, preview_line);

    uint8_t vs = snap->solving ? SOLVE_VAL_SOLVING : snap->solution_state;
    int64_t age_ms = solution_age_ms(snap, now_ms);
    char age[16] = "--";
    if (age_ms >= 0) {
        format_age_short((double)age_ms / 1000.0, age, sizeof(age));
    }
    char solve_line[240];
    const char *last = snap->solution_solved_at[0] != '\0' ? snap->solution_solved_at : "--";
    if (snap->solution_reason[0] != '\0' && vs != SOLVE_VAL_FRESH) {
        snprintf(solve_line, sizeof(solve_line),
                 "Solve: %s (%s) | age: %s\nLast: %s | historical, field motion unverified",
                 solution_state_name(vs), snap->solution_reason, age, last);
    } else {
        snprintf(solve_line, sizeof(solve_line),
                 "Solve: %s | age: %s\nLast: %s | historical, field motion unverified",
                 solution_state_name(vs), age, last);
    }
    lv_label_set_text(g_about_solve_label, solve_line);
}

static void hide_calibration_marker(void)
{
    lv_obj_t *objs[6] = {g_cal_ring, g_cal_dot, g_cal_h1, g_cal_h2, g_cal_v1, g_cal_v2};
    for (int i = 0; i < 6; i++) {
        if (objs[i] != NULL) {
            lv_obj_add_flag(objs[i], LV_OBJ_FLAG_HIDDEN);
        }
    }
}

static void refresh_calibration_ui(const app_state_t *snap, const finder_view_t *view,
                                   const finder_transform_t *tr)
{
    if (!g_calibrating) {
        hide_calibration_marker();
        return;
    }
    bool changed = g_cal_geom_changed;
    if (snap != NULL) {
        if (snap->optics.parsed) {
            if (!snap->optics.have_current_geometry) {
                changed = true;
            } else if (g_cal_geometry_key[0] != '\0' &&
                       strcmp(snap->optics.geometry_key, g_cal_geometry_key) != 0) {
                changed = true;
            }
        }
        if (snap->cam_w > 0 && snap->cam_h > 0 &&
            g_cal_frame_w > 0.5f && g_cal_frame_h > 0.5f) {
            if (abs(snap->cam_w - (int)lroundf(g_cal_frame_w)) > 1 ||
                abs(snap->cam_h - (int)lroundf(g_cal_frame_h)) > 1) {
                changed = true;
            }
        }
    }
    if (changed && !g_cal_geom_changed) {
        g_cal_geom_changed = true;
        snprintf(g_cal_message, sizeof(g_cal_message),
                 "Geometry changed: Cancel, reopen alignment, recalibrate");
    }
    bool busy = optics_busy();
    bool editable = !g_cal_saving && !g_cal_geom_changed && !busy;
    for (int i = 0; i < 4; i++) {
        set_button_enabled(g_cal_arrow_btns[i], editable);
    }
    set_button_enabled(g_cal_center_btn, editable);
    set_button_enabled(g_cal_save_btn, editable && g_cal_geometry_key[0] != '\0');
    set_button_enabled(g_cal_cancel_btn, !g_cal_saving);

    static char info[360];
    const char *second;
    if (g_cal_message[0] != '\0') {
        second = g_cal_message;
    } else if (g_cal_geom_changed) {
        second = "Geometry changed: Cancel, reopen alignment, recalibrate";
    } else if (g_cal_saving) {
        second = "Saving alignment...";
    } else {
        second = "Tap star to select; arrows fine-tune 2 px; Save writes software axis only";
    }
    snprintf(info, sizeof(info), "%s | %.1f,%.1f px | %.2fx | %dx%d frame\n%s",
             g_cal_profile_name[0] != '\0' ? g_cal_profile_name : "--",
             (double)g_cal_x, (double)g_cal_y, (double)g_zoom,
             (int)g_cal_frame_w, (int)g_cal_frame_h, second);
    static char last_info[360] = "";
    if (strcmp(last_info, info) != 0) {
        snprintf(last_info, sizeof(last_info), "%s", info);
        if (g_cal_info_label != NULL) {
            lv_label_set_text(g_cal_info_label, info);
        }
    }

    if (view == NULL || tr == NULL || !tr->valid) {
        hide_calibration_marker();
        return;
    }
    float sx = 0.0f, sy = 0.0f;
    if (!finder_cal_frame_to_screen(view, tr, g_cal_x, g_cal_y, &sx, &sy)) {
        hide_calibration_marker();
        return;
    }
    float lx = sx - view->view_x;
    float ly = sy - view->view_y;
    if (lx < 0.0f || lx > view->view_w || ly < 0.0f || ly > view->view_h) {
        hide_calibration_marker();
        return;
    }
    int cx = (int)lroundf(lx);
    int cy = (int)lroundf(ly);
    const int d = FINDER_CAL_CANDIDATE_DIAM;
    const int gap = FINDER_CAL_CANDIDATE_GAP;
    const int arm = FINDER_CAL_CANDIDATE_ARM;
    const int t = 3;
    ret_place(g_cal_ring, cx - d / 2, cy - d / 2, d, d, true);
    ret_place(g_cal_dot, cx - 4, cy - 4, 8, 8, true);
    ret_place(g_cal_h1, cx - gap - arm, cy - t / 2, arm, t, true);
    ret_place(g_cal_h2, cx + gap, cy - t / 2, arm, t, true);
    ret_place(g_cal_v1, cx - t / 2, cy - gap - arm, t, arm, true);
    ret_place(g_cal_v2, cx - t / 2, cy + gap, t, arm, true);
}

static void handle_optics_done(const app_state_t *snap)
{
    uint32_t seq = snap->optics.done_seq;
    if (seq == 0 || seq == g_optics_handled_seq) {
        return;
    }
    g_optics_handled_seq = seq;
    int op = snap->optics.done_op;
    bool ok = snap->optics.done_ok;
    const char *msg = snap->optics.done_message;
    if (op == OPTICS_OP_SAVE) {
        g_cal_saving = false;
        if (ok) {
            if (g_calibrating) {
                calibration_exit(true);
            }
            snprintf(g_align_message, sizeof(g_align_message), "%s",
                     msg[0] != '\0' ? msg : "Alignment saved");
            state_set_message(g_align_message);
        } else {
            char err[FINDER_OPTICS_MESSAGE_MAX];
            snprintf(err, sizeof(err), "Save failed: %s",
                     msg[0] != '\0' ? msg : "error");
            if (g_calibrating) {
                snprintf(g_cal_message, sizeof(g_cal_message), "%s", err);
            }
            snprintf(g_align_message, sizeof(g_align_message), "%s", err);
        }
    } else if (op == OPTICS_OP_RESET) {
        g_align_reset_armed = false;
        if (ok) {
            snprintf(g_align_message, sizeof(g_align_message), "%s",
                     msg[0] != '\0' ? msg : "Alignment reset");
            state_set_message(g_align_message);
        } else {
            snprintf(g_align_message, sizeof(g_align_message), "Reset failed: %s",
                     msg[0] != '\0' ? msg : "error");
        }
    } else if (op == OPTICS_OP_SELECT) {
        if (ok) {
            snprintf(g_align_message, sizeof(g_align_message), "%s",
                     msg[0] != '\0' ? msg : "Profile switched");
            state_set_message(g_align_message);
        } else {
            snprintf(g_align_message, sizeof(g_align_message),
                     "Profile switch failed: %s", msg[0] != '\0' ? msg : "error");
        }
    }
    refresh_alignment_ui();
}

/* ---------- Phase 07R: orientation page + reticle layer refresh ---------- */

static void ui_set_label_cached(lv_obj_t *label, char *cache, size_t cache_cap,
                                const char *text)
{
    if (label == NULL || cache == NULL || cache_cap == 0 || text == NULL) {
        return;
    }
    if (strncmp(cache, text, cache_cap) == 0) {
        return;
    }
    snprintf(cache, cache_cap, "%s", text);
    lv_label_set_text(label, text);
}

static void refresh_view_modal_ui(void)
{
    if (g_view_modal == NULL || g_orient_info_label == NULL ||
        g_orient_scale_label == NULL) {
        return;
    }
    static optics_status_t vm_st;
    static angular_scale_t vm_scale;
    finder_prefs_t prefs;
    finder_prefs_get(&prefs);
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    vm_st = s_state.optics;
    vm_scale = s_state.angular_scale;
    xSemaphoreGive(s_state_lock);

    static char info[256], info_last[256];
    char info_buf[256];
    info_buf[0] = '\0';
    if (vm_st.parsed) {
        const char *pname = vm_st.active_name[0] != '\0' ? vm_st.active_name : vm_st.active_id;
        const char *state = vm_st.active_state;
        if (strcmp(state, "calibrated") == 0 && vm_st.active_point_valid) {
            snprintf(info_buf, sizeof(info_buf),
                     "Profile: %.48s\nOptical axis: calibrated (%.1f, %.1f) px in camera frame",
                     pname, (double)vm_st.active_x, (double)vm_st.active_y);
        } else if (strcmp(state, "confirmation_required") == 0) {
            snprintf(info_buf, sizeof(info_buf),
                     "Profile: %.48s\nOptical axis: confirmation required - using image center",
                     pname);
        } else if (strcmp(state, "recalibration_required") == 0) {
            snprintf(info_buf, sizeof(info_buf),
                     "Profile: %.48s\nOptical axis: recalibration required - using image center",
                     pname);
        } else if (strcmp(state, "uncalibrated") == 0) {
            snprintf(info_buf, sizeof(info_buf),
                     "Profile: %.48s\nOptical axis: not calibrated - using image center",
                     pname);
        } else {
            snprintf(info_buf, sizeof(info_buf),
                     "Profile: %.48s\nOptical axis: %s - using image center",
                     pname, state[0] != '\0' ? state : "unavailable");
        }
    } else if (vm_st.error[0] != '\0') {
        snprintf(info_buf, sizeof(info_buf),
                 "Optics unavailable: %.60s\nOptical axis: using image center", vm_st.error);
    } else {
        snprintf(info_buf, sizeof(info_buf),
                 "Waiting for optics profile...\nOptical axis: using image center");
    }
    if (strcmp(info_last, info_buf) != 0) {
        snprintf(info, sizeof(info), "%s", info_buf);
        snprintf(info_last, sizeof(info_last), "%s", info_buf);
        lv_label_set_text(g_orient_info_label, info);
    }

    static char scale_last[220];
    char scale_buf[220];
    if (!vm_scale.parsed) {
        snprintf(scale_buf, sizeof(scale_buf), "Angular scale: waiting for host...");
    } else if (!vm_scale.available) {
        if (strcmp(vm_scale.reason, "camera_unavailable") == 0) {
            snprintf(scale_buf, sizeof(scale_buf),
                     "Angular scale: unavailable (camera/frame unavailable)");
        } else if (strcmp(vm_scale.reason, "recalibration_required") == 0) {
            snprintf(scale_buf, sizeof(scale_buf),
                     "Angular scale: unavailable (recalibrate for new geometry)");
        } else if (strcmp(vm_scale.reason, "confirmation_required") == 0) {
            snprintf(scale_buf, sizeof(scale_buf),
                     "Angular scale: unavailable (confirm camera/calibration)");
        } else {
            snprintf(scale_buf, sizeof(scale_buf),
                     "Angular scale: unavailable - Solve for scale");
        }
    } else if (vm_scale.state == ANG_SCALE_SOLVED) {
        snprintf(scale_buf, sizeof(scale_buf),
                 "Angular scale: Solved WCS | %.3f arcsec/px",
                 (double)vm_scale.pixel_scale_arcsec);
    } else if (vm_scale.state == ANG_SCALE_CACHED) {
        snprintf(scale_buf, sizeof(scale_buf),
                 "Angular scale: Cached WCS | %.3f arcsec/px (re-solve to refresh)",
                 (double)vm_scale.pixel_scale_arcsec);
    } else {
        snprintf(scale_buf, sizeof(scale_buf),
                 "Angular scale: Estimated | %.3f arcsec/px (no verified WCS)",
                 (double)vm_scale.pixel_scale_arcsec);
    }
    ui_set_label_cached(g_orient_scale_label, scale_last, sizeof(scale_last), scale_buf);

    uint8_t rot = prefs.view_rotation <= FINDER_PREFS_ROTATION_MAX ? prefs.view_rotation : 0u;
    for (int i = 0; i < 4; i++) {
        style_toggle_button(g_rot_btns[i], rot == (uint8_t)i, true);
    }
    bool fh = prefs.view_flip_h != 0u;
    bool fv = prefs.view_flip_v != 0u;
    style_toggle_button(g_flip_h_btn, fh, true);
    style_toggle_button(g_flip_v_btn, fv, true);
    static char fliph_last[24], flipv_last[24];
    lv_obj_t *fhl = g_flip_h_btn ? lv_obj_get_child(g_flip_h_btn, 0) : NULL;
    lv_obj_t *fvl = g_flip_v_btn ? lv_obj_get_child(g_flip_v_btn, 0) : NULL;
    if (fhl != NULL) {
        ui_set_label_cached(fhl, fliph_last, sizeof(fliph_last),
                            fh ? "Horizontal flip: ON" : "Horizontal flip: OFF");
    }
    if (fvl != NULL) {
        ui_set_label_cached(fvl, flipv_last, sizeof(flipv_last),
                            fv ? "Vertical flip: ON" : "Vertical flip: OFF");
    }
}

static void reticle_layer_draw_cb(lv_event_t *e)
{
    lv_layer_t *layer = lv_event_get_layer(e);
    if (layer == NULL || g_reticle_layer == NULL) {
        return;
    }
    lv_area_t area;
    lv_obj_get_coords(g_reticle_layer, &area);
    int32_t ox = area.x1;
    int32_t oy = area.y1;
    const theme_palette_t *c = pal();
    lv_draw_line_dsc_t dsc;
    lv_draw_line_dsc_init(&dsc);
    dsc.width = 2;
    /* Each ring is already a dense polyline; round caps forced two extra
     * lv_draw_sw_fill calls per segment and line-end masks forced two more
     * software masks per segment.  Butt/raw ends keep the 2 px line visually
     * continuous at shared vertices and cut software draw cost sharply. */
    dsc.round_start = 0;
    dsc.round_end = 0;
    dsc.raw_end = 1;
    dsc.opa = LV_OPA_COVER;
    dsc.color = lv_color_hex(g_ring_estimated ? c->accent : c->ring);
    /* Partial dirty areas are common during zoom/pan; skip segments whose
     * expanded bounding box cannot touch this layer's clip area. */
    lv_area_t clip = layer->_clip_area;
    for (int i = 0; i < g_ring_segment_count && i < FINDER_RETICLE_MAX_SEGMENTS; i++) {
        int32_t x1 = ox + (int32_t)lroundf(g_ring_segments[i].x1);
        int32_t y1 = oy + (int32_t)lroundf(g_ring_segments[i].y1);
        int32_t x2 = ox + (int32_t)lroundf(g_ring_segments[i].x2);
        int32_t y2 = oy + (int32_t)lroundf(g_ring_segments[i].y2);
        int32_t minx = x1 < x2 ? x1 : x2;
        int32_t maxx = x1 > x2 ? x1 : x2;
        int32_t miny = y1 < y2 ? y1 : y2;
        int32_t maxy = y1 > y2 ? y1 : y2;
        if (maxx + 4 < clip.x1 || minx - 4 > clip.x2 ||
            maxy + 4 < clip.y1 || miny - 4 > clip.y2) {
            continue;
        }
        dsc.p1.x = x1;
        dsc.p1.y = y1;
        dsc.p2.x = x2;
        dsc.p2.y = y2;
        lv_draw_line(layer, &dsc);
    }
}

static void diag_collect_report(const app_state_t *snap, link_state_t link_state,
                                finder_diag_report_t *out)
{
    finder_diag_facts_t f;
    memset(&f, 0, sizeof(f));
    f.now_ms = esp_timer_get_time() / 1000;
    f.link_state = (uint8_t)link_state;   /* link_state_t order matches finder_diag_link_t */
    f.link_code_present = usb_link_pair_code()[0] != '\0';
    f.last_usb_rx_ms = usb_link_last_rx_ms();
    f.last_auth_error_ms = usb_link_last_auth_error_ms();
    f.last_auth_ok_ms = usb_link_last_ok_rx_ms();
    f.camera_poll_ok = snap->camera_poll_ok;
    f.camera_updated_ms = snap->camera_updated_ms;
    f.camera_connected = snap->camera_ok;
    f.camera_device_state = snap->camera_device_state;
    snprintf(f.camera_name, sizeof(f.camera_name), "%s", snap->camera_name);
    finder_diag_host_t host_copy;
    finder_preview_health_t pv_copy;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    host_copy = s_diag_host;
    pv_copy = s_pv_health;
    xSemaphoreGive(s_state_lock);
    bool paused = !g_screen_on || (g_preview_pause && !s_sys_open);
    finder_diag_compute(&f, &host_copy, &pv_copy, paused, out);
    /* Hysteresis state is owned by the UI copy of the preview health struct. */
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    s_pv_health.published_state = pv_copy.published_state;
    s_pv_health.published_since_ms = pv_copy.published_since_ms;
    s_pv_health.candidate_state = pv_copy.candidate_state;
    s_pv_health.candidate_since_ms = pv_copy.candidate_since_ms;
    xSemaphoreGive(s_state_lock);
}

static void update_ui(lv_timer_t *timer)
{
    (void)timer;
    finder_prefs_t prefs;
    finder_prefs_get(&prefs);
    g_theme = prefs.theme <= FINDER_PREFS_THEME_MAX ? prefs.theme : FINDER_PREFS_DEFAULT_THEME;
    g_brightness = prefs.brightness;
    finder_prefs_tick();

    /* Startup guard: keep backlight dark until the first preview frame or a
     * bounded timeout after UI construction, then restore saved brightness. */
    if (g_boot_backlight_pending) {
        int64_t now_ms = esp_timer_get_time() / 1000;
        if (g_first_frame_ready ||
            (now_ms - g_boot_ms) >= (int64_t)FINDER_BOOT_BACKLIGHT_TIMEOUT_MS) {
            g_boot_backlight_pending = false;
            if (g_screen_on) {
                set_backlight(g_brightness);
            }
            FINDER_LOGD(FINDER_TAG_UI, "backlight ready (%s)",
                        g_first_frame_ready ? "frame" : "timeout");
        }
    }

    /* snapshot */
    static app_state_t snap;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    snap = s_state;
    xSemaphoreGive(s_state_lock);

    g_modal_open = modal_any_open();
    handle_optics_done(&snap);
    g_modal_open = modal_any_open();
    if (g_align_reset_armed && (lv_tick_get() - g_align_reset_arm_tick) > 4000u) {
        g_align_reset_armed = false;
        if (g_alignment_modal != NULL && !lv_obj_has_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN)) {
            g_align_message[0] = '\0';
            refresh_alignment_ui();
        }
    }

    /* ---- touch gesture state machine ------------------------------------- */
#if FINDER_SIM_STOP_ENABLED
    bool stop_triggered = false;
    uint32_t stop_page_gen = s_stop_touch_gen;
    /* From here until the end-of-tick refresh the STOP view may be stale
     * (page switches planned below): keep the key-scan task idle. */
    g_stop_view_hold = true;
    if (stop_modal_page_changing()) {
        /* Modal/page visibility changes this tick (or a page was opened or
         * closed since the last tick) and the page is still the same layout:
         * new page generation, STOP hit revoked and pending press edges
         * dropped BEFORE the visibility change below. */
        stop_ui_gen_revoke();
        stop_page_gen = s_stop_touch_gen;
    }
    if (!g_stop_layout_pending && !g_stop_apply_pending) {
        /* Page layout: first tick (boot, s_stop_layout_done == -1) and any
         * page switch requested since the last tick apply the hidden chrome
         * and the fixed screen geometry before this frame's gestures.  A
         * contact held across the switch only latches. */
        int page_state = stop_layout_want_state();
        if (s_stop_layout_done < 0 || g_stop_layout_hidden_done != page_state) {
            stop_ui_gen_revoke();
            stop_page_gen = s_stop_touch_gen;
            stop_layout_hide_page(page_state);
            stop_layout_apply_now();
        }
    }
#endif
    {
        int count = bsp_touch_raw_count();
        int rx = 0, ry = 0;
        uint32_t now = lv_tick_get();
        static int last_count = 0;
        int was_count = last_count;
#if FINDER_SIM_STOP_ENABLED
        /* Phase 15R4: one bounded sample counter per 40 ms tick (edges are
         * counted, never the full contact trajectory) plus a low-frequency
         * heartbeat log with the build id. */
        /* 15R4A-5: read errors come from the SIM-only BSP GT911 counter
         * delta; the touch-loop sample carries the count it consumed. */
        static uint32_t s_obs_bsp_err_seen = 0;
        bsp_touch_diag_t obs_td;
        bsp_touch_diag_snapshot(&obs_td);
        uint32_t obs_new_err = obs_td.read_errors - s_obs_bsp_err_seen;
        bool obs_read_error = obs_td.read_errors != s_obs_bsp_err_seen &&
                              (int32_t)obs_new_err > 0;
        s_obs_bsp_err_seen = obs_td.read_errors;
        finder_obs_note_touch_sample((uint8_t)(count > 0 ? count : 0),
                                     obs_read_error,
                                     count > 0 && was_count == 0,
                                     count == 0 && was_count > 0);
        if (obs_read_error) {
            /* 15R4A-5: BSP read error edge (from the BSP counter delta),
             * never per normal sample. */
            finder_obs_event(FINDER_OBS_SRC_BSP, "obs", "bsp", esp_timer_get_time() / 1000,
                             "read_error", "touch");
        }
        static int64_t s_obs_hb_last_ms = 0;
        int64_t obs_now_ms = esp_timer_get_time() / 1000;
        if (s_obs_hb_last_ms == 0) {
            s_obs_hb_last_ms = obs_now_ms;
        }
        if (obs_now_ms - s_obs_hb_last_ms >= 30000) {
            s_obs_hb_last_ms = obs_now_ms;
            /* 15R4A-5: one heartbeat event per 30 s period on the default
             * operation (alias "obs"): 8 per >2 periods, never per tick. */
            finder_obs_event(FINDER_OBS_SRC_HEARTBEAT, "obs", "heartbeat",
                             obs_now_ms, "ok", "");
            const finder_obs_counters_t *oc = finder_obs_counters();
            bsp_touch_diag_t td;
            bsp_touch_diag_snapshot(&td);
            ESP_LOGI(FINDER_TAG_UI,
                        "obs hb build=%s boot_reason=%lu up_ms=%lld samples=%lu "
                        "press_edges=%lu stop_sent=%lu resp_ok=%lu final=%lu/%lu/%lu "
                        "bsp_samples=%lu bsp_read_err=%lu bsp_press=%lu "
                        "bsp_release=%lu bsp_max_pts=%lu",
                        oc->build_id, (unsigned long)oc->boot_reason,
                        (long long)obs_now_ms,
                        (unsigned long)oc->touch_samples,
                        (unsigned long)oc->touch_press_edges,
                        (unsigned long)oc->stop_sent,
                        (unsigned long)oc->stop_resp_matched,
                        (unsigned long)oc->stop_final_states[3],
                        (unsigned long)oc->stop_final_states[4],
                        (unsigned long)oc->stop_final_states[5],
                        (unsigned long)td.samples,
                        (unsigned long)td.read_errors,
                        (unsigned long)td.press_edges,
                        (unsigned long)td.release_edges,
                        (unsigned long)td.max_points);
        }
#endif
        if (count != last_count) {
            last_count = count;
            FINDER_LOGD(FINDER_TAG_UI, "touch points %d", count);
        }
        if (count > 0) bsp_touch_raw_point(0, &rx, &ry);

        if (!g_screen_on) {
#if FINDER_SIM_STOP_ENABLED
            /* Black screen: no STOP action; the first touch only wakes.
             * The raw contacts are fed with screen_on=false so a finger
             * that lands (or is held) inside the STOP rectangle on the black
             * page is latched and can never become a fresh press on the next
             * page; screen_wake() bumps the page generation and the wake
             * swallow blocks hits until every finger lifts. */
            if (count > 0) {
                int dark_xs[FINDER_STOP_TOUCH_MAX] = {0};
                int dark_ys[FINDER_STOP_TOUCH_MAX] = {0};
                int dark_n = 0;
                for (int di = 0; di < count && di < FINDER_STOP_TOUCH_MAX; di++) {
                    if (!bsp_touch_raw_point(di, &dark_xs[di], &dark_ys[di])) {
                        break;
                    }
                    dark_n++;
                }
                g_stop_in.screen_on = false;
                g_stop_in.control_ready = false;
                g_stop_view_valid = false;
                finder_stop_touch_update_gated(&g_stop_touch, &g_stop_in, dark_n,
                                               dark_xs, dark_ys, &g_stop_dr);
            } else if (g_stop_touch.down_latched) {
                g_stop_in.screen_on = false;
                finder_stop_touch_update_gated(&g_stop_touch, &g_stop_in, 0,
                                               NULL, NULL, &g_stop_dr);
            }
#endif
            if (count == 0) {
                if (g_sleep_need_release) {
                    g_sleep_need_release = false;
                }
#if FINDER_SIM_STOP_ENABLED
                /* Black page seen with no contact: fresh latch. */
                if (g_stop_touch.down_latched) {
                    finder_stop_touch_reset(&g_stop_touch);
                }
#endif
            } else if (!g_sleep_need_release) {
                screen_wake();
            }
            g_touch_active = false;
            g_preview_touch = false;
            g_drag_active = false;
            g_pinch_active = false;
            g_pinch_to_single = false;
            g_lp_candidate = false;
            finder_tap_reset(&g_tap);
        } else if (g_wake_swallow) {
#if FINDER_SIM_STOP_ENABLED
            /* Wake swallow: STOP not visible/hit yet; the wake contact is
             * swallowed until every finger lifts.  Reset only on the
             * release poll so the first visible frame starts with a fresh
             * latch (a finger still down must lift before pressing). */
            if (count == 0) {
                finder_stop_touch_reset(&g_stop_touch);
            }
#endif
            if (count == 0) {
                g_wake_swallow = false;
                if (g_sleep_overlay != NULL) {
                    lv_obj_add_flag(g_sleep_overlay, LV_OBJ_FLAG_HIDDEN);
                }
                g_last_activity_tick = now;
                FINDER_LOGD(FINDER_TAG_UI, "wake released");
            }
            g_touch_active = false;
            g_preview_touch = false;
            g_drag_active = false;
            g_pinch_active = false;
            g_pinch_to_single = false;
            g_lp_candidate = false;
            finder_tap_reset(&g_tap);
        } else {
            if (count > 0) {
                g_last_activity_tick = now;
            }
#if FINDER_SIM_STOP_ENABLED
            int stop_xs[FINDER_STOP_TOUCH_MAX] = {0};
            int stop_ys[FINDER_STOP_TOUCH_MAX] = {0};
            int stop_n = 0;
            for (int si = 0; si < count && si < FINDER_STOP_TOUCH_MAX; si++) {
                if (!bsp_touch_raw_point(si, &stop_xs[si], &stop_ys[si])) {
                    break;
                }
                stop_n++;
            }
            /* Quick-tap memory: the key-scan task saw a fresh press on the
             * visible STOP that disappeared before this 40 ms tick (0 -> 1 ->
             * 0 between two polls).  It is only an input to the one shared
             * gated judgement below: if the contact is still unobserved and
             * STOP is now hittable, count=1 at the STOP point is fed through
             * stop_touch_deliver -> stop_button_trigger (never a second
             * trigger source, never while another contact is down). */
            bool stop_quick = (stop_n == 0) && (was_count == 0) &&
                              stop_scan_take_stop_tap(stop_page_gen);
            if (stop_quick && g_stop_view_valid && g_stop_view.hit_enabled &&
                !g_stop_in.occluded) {
                stop_xs[0] = FINDER_STOP_BTN_X + FINDER_STOP_BTN_W / 2;
                stop_ys[0] = FINDER_STOP_BTN_Y + FINDER_STOP_BTN_H / 2;
                stop_n = 1;
            }
            /* Shared gated judgement: hidden/black/wake/occluded contacts
             * never trigger; preview gestures are not allowed in the visible
             * STOP rectangle. */
            stop_touch_deliver(stop_n, stop_xs, stop_ys, false);
            if (g_stop_dr.trigger) {
                stop_triggered = true;
            }
            bool stop_consume = g_stop_dr.consume_gesture || stop_quick;
            if (stop_consume) {
                g_touch_active = false;
                g_preview_touch = false;
                g_drag_active = false;
                g_pinch_active = false;
                g_pinch_to_single = false;
                g_lp_candidate = false;
                finder_tap_reset(&g_tap);
            }
            if (!stop_consume && count == 0 && stop_quick) {
                /* The key-scan task saw a fresh press on the visible STOP
                 * that this tick could not use (hidden now, occluded or
                 * another contact is down): that edge is spent and must not
                 * survive into a later frame as a press.  A non-STOP
                 * gesture in progress keeps its own latch. */
                stop_scan_consume();
                g_touch_active = false;
                g_preview_touch = false;
                g_drag_active = false;
                g_pinch_active = false;
                g_pinch_to_single = false;
                g_lp_candidate = false;
                finder_tap_reset(&g_tap);
            }
            if (!stop_consume) {
#endif
            if (g_modal_open) {
                finder_tap_reset(&g_tap);
                g_lp_candidate = false;
            }

            bool started = (count > 0 && was_count == 0);
            if (started) {
                g_touch_active = true;
                g_preview_touch = preview_point_allowed(rx, ry);
                g_drag_active = false;
                g_pinch_active = false;
                g_pinch_to_single = false;
                g_press_start_point.x = rx;
                g_press_start_point.y = ry;
                g_last_touch.x = rx;
                g_last_touch.y = ry;
                g_press_start_tick = now;
                if (g_preview_touch && !g_calibrating) {
                    finder_tap_event_t ev = finder_tap_press(&g_tap, now, rx, ry);
                    handle_tap_event(ev);
                } else {
                    finder_tap_reset(&g_tap);
                }
                g_lp_candidate = (!g_modal_open && !g_calibrating && !g_immersive &&
                                  ry < STATUS_H && !status_point_on_control(rx, ry));
#if FINDER_SIM_STOP_ENABLED
                /* Over EXP/GAIN page or overlay the visible STOP only gives
                 * local feedback; a hold there is not a status long press. */
                if (finder_stop_hit_test(&g_stop_in, rx, ry)) {
                    g_lp_candidate = false;
                }
#endif
                if (g_lp_candidate) {
                    g_lp_start_tick = now;
                    g_lp_point.x = rx;
                    g_lp_point.y = ry;
                }
            }

            if (count >= 2) {
                g_lp_candidate = false;
                if (g_preview_touch && !g_modal_open) {
                    int x1 = 0, y1 = 0;
                    if (bsp_touch_raw_point(1, &x1, &y1) && preview_point_allowed(x1, y1)) {
                        float dx = (float)(rx - x1), dy = (float)(ry - y1);
                        float dist = sqrtf(dx * dx + dy * dy);
                        if (!g_pinch_active) {
                            g_pinch_active = true;
                            g_pinch_to_single = false;
                            g_drag_active = false;
                            g_pinch_base_zoom = g_zoom;
                            g_pinch_base_dist = dist > 1.0f ? dist : 1.0f;
                            finder_tap_reset(&g_tap);
                            FINDER_LOGD(FINDER_TAG_UI, "pinch start dist %.0f zoom %.2f",
                                        (double)dist, (double)g_zoom);
                        } else if (dist > 1.0f) {
                            apply_zoom(g_pinch_base_zoom * dist / g_pinch_base_dist);
                        }
                        g_pinch_end_time = now;
                    }
                }
            } else if (count == 1) {
                if (was_count >= 2) {
                    /* Pinch -> single finger: ignore the remaining finger until
                     * every contact lifts so no ghost tap can fire. */
                    if (g_pinch_active) {
                        g_pinch_active = false;
                        g_pinch_end_time = now;
                        FINDER_LOGD(FINDER_TAG_UI, "pinch end zoom %.2f", (double)g_zoom);
                    }
                    g_pinch_to_single = true;
                    g_drag_active = false;
                    g_lp_candidate = false;
                    finder_tap_reset(&g_tap);
                }
                if (!g_modal_open && g_preview_touch && !g_pinch_active && !g_pinch_to_single) {
                    if (!g_drag_active) {
                        int adx = abs(rx - g_press_start_point.x);
                        int ady = abs(ry - g_press_start_point.y);
                        if (adx >= FINDER_DRAG_THRESHOLD_PX || ady >= FINDER_DRAG_THRESHOLD_PX) {
                            g_drag_active = true;
                            g_lp_candidate = false;
                            finder_tap_reset(&g_tap);
                        }
                    }
                    if (g_drag_active) {
                        g_pan_x += (float)(rx - g_last_touch.x);
                        g_pan_y += (float)(ry - g_last_touch.y);
                    }
                    g_last_touch.x = rx;
                    g_last_touch.y = ry;
                } else if (!g_modal_open && !g_preview_touch && g_lp_candidate) {
                    if ((now - g_lp_start_tick) >= FINDER_LONG_PRESS_MS &&
                        abs(rx - g_lp_point.x) < FINDER_LONG_PRESS_MOVE_PX &&
                        abs(ry - g_lp_point.y) < FINDER_LONG_PRESS_MOVE_PX) {
                        g_lp_candidate = false;
                        finder_tap_reset(&g_tap);
                        screen_sleep();
                    }
                }
            } else { /* count == 0 */
                if (g_touch_active) {
                    bool had_pinch = g_pinch_active;
                    bool pinch_single = g_pinch_to_single;
                    if (g_pinch_active) {
                        g_pinch_active = false;
                        FINDER_LOGD(FINDER_TAG_UI, "pinch end zoom %.2f", (double)g_zoom);
                    }
                    if (!g_modal_open && g_preview_touch && !had_pinch && !pinch_single &&
                        !g_drag_active) {
                        int ex = g_last_touch.x, ey = g_last_touch.y;
                        int adx = abs(ex - g_press_start_point.x);
                        int ady = abs(ey - g_press_start_point.y);
                        uint32_t duration = now - g_press_start_tick;
                        bool is_tap = duration < FINDER_TAP_MAX_MS &&
                                      adx < FINDER_TAP_MAX_MOVE_PX &&
                                      ady < FINDER_TAP_MAX_MOVE_PX;
                        if (is_tap) {
                            FINDER_LOGD(FINDER_TAG_UI, "tap %d,%d dur %u", ex, ey,
                                        (unsigned)duration);
                            if (g_calibrating) {
                                calibration_pick_screen(ex, ey);
                            }
                        }
                        if (g_calibrating) {
                            finder_tap_reset(&g_tap);
                        } else {
                            finder_tap_event_t ev =
                                finder_tap_release(&g_tap, now, ex, ey, is_tap);
                            handle_tap_event(ev);
                        }
                    }
                    g_touch_active = false;
                    g_preview_touch = false;
                    g_drag_active = false;
                    g_pinch_to_single = false;
                    g_lp_candidate = false;
                }
            }

            if (!g_modal_open && !g_calibrating) {
                finder_tap_event_t tev = finder_tap_tick(&g_tap, now, count == 0);
                handle_tap_event(tev);
            }
#if FINDER_SIM_STOP_ENABLED
            }
#endif
        }
    }

#if FINDER_SIM_STOP_ENABLED
    stop_ui_refresh();
    sync_ui_refresh();
    if (stop_triggered) {
        xSemaphoreTake(s_state_lock, portMAX_DELAY);
        snap = s_state;
        xSemaphoreGive(s_state_lock);
    }
    /* Quick-tap fallback for the status-bar EXP/GAIN buttons: a fresh press
     * seen by the key-scan task that LVGL's 15 ms sampling missed opens the
     * same page the LVGL click would have opened. */
    if (!stop_triggered && g_screen_on && !g_wake_swallow && !g_modal_open &&
        !g_calibrating && g_stop_view_valid && g_stop_view.hit_enabled) {
        uint32_t quick_status = stop_scan_take_status_mask(stop_page_gen);
        if (quick_status != 0) {
            /* Same rules as the EXP/GAIN LVGL click handlers (overlay/param
             * page or calibration never opens a parameter page). */
            bool overlay_open = g_overlay_modal != NULL &&
                !lv_obj_has_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
            bool cam_ok = camera_controls_ready();
            if (!overlay_open && !g_calibrating) {
                if (!cam_ok) {
                    state_set_message("Select a camera first");
                } else if (quick_status & 1u) {
                    open_param(1);
                } else if (quick_status & 2u) {
                    open_param(2);
                }
            }
        }
    }
#endif

    /* ---- auto screen off (inactivity) ---- */
    if (g_screen_on && !g_wake_swallow && !g_boot_backlight_pending &&
        !s_startup_ui_visible &&
        !g_calibrating && !snap.assist_active && prefs.screen_timeout_s > 0) {
        uint32_t idle = lv_tick_get() - g_last_activity_tick;
        if (idle >= (uint32_t)prefs.screen_timeout_s * 1000u) {
            screen_sleep();
        }
    }

    /* ---- status bar ---- */
    const theme_palette_t *c = pal();
    link_state_t link_state = usb_link_state();
    static finder_diag_report_t diag_report;
    diag_collect_report(&snap, link_state, &diag_report);
    refresh_camera_ui(&snap, link_state == LINK_STATE_PAIRED, &diag_report);
    bool cam_ready = camera_controls_ready();
    /* Critical resource failure replaces any normal status with an explicit
     * error so a stalled UI never looks healthy. */
    if (s_boot_init_done &&
        (!finder_health_resource_ok(FINDER_RES_USB_LINK) ||
         !finder_health_critical_ready())) {
        bool usb_failed = !finder_health_resource_ok(FINDER_RES_USB_LINK);
        lv_label_set_text(g_status_left, usb_failed ? "USB error" : "Memory error");
        lv_obj_set_style_text_color(g_status_left, lv_color_hex(c->bad), 0);
    } else if (link_state == LINK_STATE_UNPAIRED && usb_link_pair_code()[0] != '\0') {
        /* Pairing code stays visible while waiting for TouchUI confirmation. */
        lv_label_set_text_fmt(g_status_left, "Pair %s", usb_link_pair_code());
        lv_obj_set_style_text_color(g_status_left, lv_color_hex(c->accent), 0);
    } else {
        lv_label_set_text(g_status_left, finder_diag_primary_text(diag_report.primary));
        lv_obj_set_style_text_color(g_status_left,
            lv_color_hex(role_color(finder_diag_primary_role(diag_report.primary))), 0);
    }
    /* Phase 11: priority-ordered recovery / fault notices.  Higher-priority
     * notices (assist restore, auth, USB) are never overwritten by ordinary
     * feedback (enforced in state_set_message_prio). */
    {
        static uint8_t s_prev_primary = 0xFF;
        uint8_t now_primary = diag_report.primary;
        if (now_primary != s_prev_primary) {
            uint8_t prev = s_prev_primary;
            s_prev_primary = now_primary;
            if (prev == FINDER_PRIMARY_GATEWAY_OFFLINE ||
                prev == FINDER_PRIMARY_GATEWAY_STARTING ||
                prev == FINDER_PRIMARY_SHARPCAP_OFFLINE ||
                prev == FINDER_PRIMARY_SHARPCAP_UNAVAILABLE ||
                prev == FINDER_PRIMARY_ADAPTER_UNAVAILABLE) {
                state_clear_message_prio(FINDER_MSG_PRIO_HOST);
            }
            if (prev == FINDER_PRIMARY_AUTH_FAILED) {
                state_clear_message_prio(FINDER_MSG_PRIO_AUTH);
            }
            if (prev == FINDER_PRIMARY_RECONNECTING &&
                now_primary != FINDER_PRIMARY_RECONNECTING) {
                state_clear_message_prio(FINDER_MSG_PRIO_USB);
                state_set_message_prio("USB connected", FINDER_MSG_PRIO_INFO);
            }
            if (prev == FINDER_PRIMARY_RESTORING_PREVIEW &&
                now_primary != FINDER_PRIMARY_RESTORING_PREVIEW) {
                state_clear_message_prio(FINDER_MSG_PRIO_PREVIEW);
            }
            switch (now_primary) {
            case FINDER_PRIMARY_GATEWAY_STARTING:
                state_set_message_prio("Gateway starting", FINDER_MSG_PRIO_HOST);
                break;
            case FINDER_PRIMARY_GATEWAY_OFFLINE:
                state_set_message_prio("Gateway offline", FINDER_MSG_PRIO_HOST);
                break;
            case FINDER_PRIMARY_SHARPCAP_OFFLINE:
                state_set_message_prio("SharpCap offline", FINDER_MSG_PRIO_HOST);
                break;
            case FINDER_PRIMARY_SHARPCAP_UNAVAILABLE:
                state_set_message_prio("SharpCap unavailable", FINDER_MSG_PRIO_HOST);
                break;
            case FINDER_PRIMARY_ADAPTER_UNAVAILABLE:
                state_set_message_prio("Adapter unavailable", FINDER_MSG_PRIO_HOST);
                break;
            case FINDER_PRIMARY_AUTH_FAILED:
                state_set_message_prio("Authentication failed", FINDER_MSG_PRIO_AUTH);
                break;
            case FINDER_PRIMARY_RECONNECTING:
                state_set_message_prio("Reconnecting...", FINDER_MSG_PRIO_USB);
                break;
            case FINDER_PRIMARY_RESTORING_PREVIEW:
                state_set_message_prio("Restoring preview...", FINDER_MSG_PRIO_PREVIEW);
                break;
            default:
                break;
            }
        }
    }
    /* Phase 14R1: persistent low-memory/resource explanation.  It never
     * overwrites the higher-priority assist-restore or auth notices. */
    if (s_boot_init_done) {
        char missing[128];
        finder_health_missing_summary(missing, sizeof(missing));
        bool missing_any = strcmp(missing, "none") != 0;
        static char s_last_missing[128] = "";
        static bool s_last_missing_any = false;
        if (missing_any != s_last_missing_any ||
            (missing_any && strcmp(s_last_missing, missing) != 0)) {
            if (missing_any) {
                ESP_LOGE(FINDER_TAG_APP, "resource unavailable: %s", missing);
            } else {
                ESP_LOGI(FINDER_TAG_APP, "resources recovered");
            }
            snprintf(s_last_missing, sizeof(s_last_missing), "%s", missing);
            s_last_missing_any = missing_any;
        }
        if (missing_any) {
            char resource_msg[160];
            snprintf(resource_msg, sizeof(resource_msg), "Resource error: %s", missing);
            state_set_message_prio(resource_msg, FINDER_MSG_PRIO_RESOURCE);
        }
    }
    if (g_sys_modal != NULL && !lv_obj_has_flag(g_sys_modal, LV_OBJ_FLAG_HIDDEN)) {
        static uint32_t s_sys_tick = 0;
        uint32_t now_sys = lv_tick_get();
        if ((now_sys - s_sys_tick) >= 400u) {
            s_sys_tick = now_sys;
            bool sys_paused = !g_screen_on || (g_preview_pause && !s_sys_open);
            refresh_sys_status_ui(&snap, &diag_report, sys_paused);
        }
    }
    if (cam_ready && snap.exp_avail) {
        char val[32], txt[48];
        format_exp_value(val, sizeof(val), snap.exp_value);
        snprintf(txt, sizeof(txt), "EXP %s", val);
        lv_label_set_text(g_exp_btn_label, txt);
    } else {
        lv_label_set_text(g_exp_btn_label, "EXP --");
    }
    if (cam_ready && snap.gain_avail) {
        char gval[24], gtxt[40];
        format_gain_value(gval, sizeof(gval), snap.gain_value);
        snprintf(gtxt, sizeof(gtxt), "GAIN %s", gval);
        lv_label_set_text(g_gain_btn_label, gtxt);
    } else {
        lv_label_set_text(g_gain_btn_label, "GAIN --");
    }
    lv_obj_t *gate_btns[4] = {g_exp_btn, g_gain_btn, g_solve_btn, g_overlay_btn};
    for (int gi = 0; gi < 4; gi++) {
        if (gate_btns[gi] == NULL) {
            continue;
        }
        if (cam_ready) lv_obj_remove_state(gate_btns[gi], LV_STATE_DISABLED);
        else lv_obj_add_state(gate_btns[gi], LV_STATE_DISABLED);
    }
    char right[96];
    int64_t now_ms_ui = esp_timer_get_time() / 1000;
    int64_t solve_age_ms = solution_age_ms(&snap, now_ms_ui);
    char solve_age[16] = "";
    if (solve_age_ms >= 0) {
        format_age_short((double)solve_age_ms / 1000.0, solve_age, sizeof(solve_age));
    }
    uint8_t right_role = LBL_ACCENT;
    if (snap.solving || (snap.validity_seen && snap.solution_state == SOLVE_VAL_SOLVING)) {
        snprintf(right, sizeof(right), "Solving...");
    } else if (snap.validity_seen) {
        switch (snap.solution_state) {
        case SOLVE_VAL_FRESH:
            snprintf(right, sizeof(right), "%s %s",
                     snap.solve_text[0] != '\0' ? snap.solve_text : "Solved", solve_age);
            break;
        case SOLVE_VAL_STALE:
            if (solve_age[0] != '\0') {
                snprintf(right, sizeof(right), "Stale %s: re-solve", solve_age);
            } else {
                snprintf(right, sizeof(right), "Stale: re-solve");
            }
            right_role = LBL_BAD;
            break;
        case SOLVE_VAL_FAILED:
            snprintf(right, sizeof(right), "Solve failed");
            right_role = LBL_BAD;
            break;
        case SOLVE_VAL_UNKNOWN:
            snprintf(right, sizeof(right), "Unverified: re-solve");
            right_role = LBL_INFO;
            break;
        default:
            snprintf(right, sizeof(right), "No solve");
            break;
        }
    } else if (snap.solve_text[0] == '\0') {
        snprintf(right, sizeof(right), "No solve");
    } else if (strcmp(snap.solve_text, "Solve failed") == 0 || snap.solving) {
        snprintf(right, sizeof(right), "Solve failed");
        right_role = LBL_BAD;
    } else {
        snprintf(right, sizeof(right), "%s %s", snap.solve_text, solve_age);
    }
    lv_label_set_text(g_status_right, right);
    lv_obj_set_style_text_color(g_status_right, lv_color_hex(role_color(right_role)), 0);

    /* ---- bottom main buttons + feedback ---- */
    lv_label_set_text(g_solve_btn_label,
                      !cam_ready ? "Solve" :
                      (snap.assist_active ? "Assist..." : (snap.solving ? "Solving..." : "Solve")));
    lv_obj_set_style_bg_color(g_solve_btn,
                              lv_color_hex((snap.solving || snap.assist_active) ? c->btn_active : c->btn), 0);
    lv_obj_set_style_bg_color(g_overlay_btn,
                              lv_color_hex((cam_ready && snap.overlay_enabled) ? c->btn_active : c->btn), 0);
    lv_label_set_text(g_overlay_btn_label,
                      (cam_ready && snap.overlay_enabled) ? "Overlay ON" : "Overlay");
    lv_label_set_text(g_message_label, snap.message);

    if (g_params_open) {
        static float last_exp = -1.0f, last_gain = -1.0f;
        static int last_en = -1, last_gn = -1;
        static uint8_t last_theme = 255;
        if (snap.exp_value != last_exp || snap.gain_value != last_gain ||
            snap.exp_n != last_en || snap.gain_n != last_gn || g_theme != last_theme) {
            last_exp = snap.exp_value;
            last_gain = snap.gain_value;
            last_en = snap.exp_n;
            last_gn = snap.gain_n;
            last_theme = g_theme;
            refresh_param_ui();
        }
    }
    finder_freshness_t fresh_snap;
    freshness_copy(&fresh_snap);
    finder_preview_state_t preview_state =
        finder_freshness_classify(&fresh_snap, esp_timer_get_time() / 1000,
                                  link_state == LINK_STATE_PAIRED);
    static finder_preview_state_t s_prev_preview_state = FINDER_PREVIEW_UNKNOWN;
    if (link_state == LINK_STATE_PAIRED && preview_state != s_prev_preview_state) {
        if (preview_state == FINDER_PREVIEW_STALLED) {
            /* Only a genuine stall (host state or local age beyond exposure
             * waiting window) gets this notice; long exposures stay WAITING. */
            state_set_message_prio("Preview stalled: no new frame",
                                   FINDER_MSG_PRIO_PREVIEW);
        } else if (s_prev_preview_state == FINDER_PREVIEW_STALLED &&
                   preview_state == FINDER_PREVIEW_LIVE) {
            state_clear_message_prio(FINDER_MSG_PRIO_PREVIEW);
            state_set_message("Preview live");
        }
        s_prev_preview_state = preview_state;
    }
    if (g_modal != NULL && !lv_obj_has_flag(g_modal, LV_OBJ_FLAG_HIDDEN)) {
        refresh_about_status(&snap, &fresh_snap, link_state == LINK_STATE_PAIRED);
    }
    if (g_alignment_modal != NULL &&
        !lv_obj_has_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN)) {
        static uint32_t s_align_gen = 0xFFFFFFFFu;
        static uint32_t s_align_seq = 0xFFFFFFFFu;
        static uint32_t s_align_tick = 0;
        uint32_t now_align = lv_tick_get();
        if (snap.optics.generation != s_align_gen ||
            snap.optics.done_seq != s_align_seq ||
            (now_align - s_align_tick) > 500u) {
            s_align_gen = snap.optics.generation;
            s_align_seq = snap.optics.done_seq;
            s_align_tick = now_align;
            refresh_alignment_ui();
        }
    }
    if (g_view_modal != NULL &&
        !lv_obj_has_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN)) {
        static uint32_t s_view_gen = 0xFFFFFFFFu;
        static uint32_t s_view_seq = 0xFFFFFFFFu;
        static uint32_t s_view_scale_gen = 0xFFFFFFFFu;
        static uint32_t s_view_tick = 0;
        uint32_t now_view = lv_tick_get();
        if (snap.optics.generation != s_view_gen ||
            snap.optics.done_seq != s_view_seq ||
            snap.angular_scale.generation != s_view_scale_gen ||
            (now_view - s_view_tick) > 500u) {
            s_view_gen = snap.optics.generation;
            s_view_seq = snap.optics.done_seq;
            s_view_scale_gen = snap.angular_scale.generation;
            s_view_tick = now_view;
            refresh_view_modal_ui();
        }
    }

    if (g_target_modal != NULL &&
        !lv_obj_has_flag(g_target_modal, LV_OBJ_FLAG_HIDDEN)) {
        static uint32_t s_target_tick = 0;
        uint32_t now_target = lv_tick_get();
        if ((now_target - s_target_tick) >= 300u) {
            s_target_tick = now_target;
            refresh_target_modal_ui();
        }
    }
    if (solve_assist_modal_visible()) {
        static uint32_t s_assist_tick = 0;
        uint32_t now_assist = lv_tick_get();
        if ((now_assist - s_assist_tick) >= 150u) {
            s_assist_tick = now_assist;
            refresh_solve_assist_modal_ui();
        }
    }

    /* ---- preview transform (unified finder_coords pipeline) ---- */
    bool lock_paired = link_state == LINK_STATE_PAIRED;
    if (snap.img_w <= 0 || snap.img_h <= 0) {
        if (g_img != NULL) {
            lv_obj_add_flag(g_img, LV_OBJ_FLAG_HIDDEN);
        }
        hide_calibration_marker();
        refresh_reticle_ui(prefs.reticle_mode, &snap, NULL, NULL);
        refresh_target_lock_ui(&snap, &prefs, lock_paired, NULL, NULL);
        g_hit_count = 0;
        return;
    }
    finder_view_t view;
    finder_transform_t tr;
    memset(&view, 0, sizeof(view));
    memset(&tr, 0, sizeof(tr));
    if (!build_finder_view_from_snap(&snap, &view, &tr)) {
        refresh_reticle_ui(prefs.reticle_mode, &snap, &view, &tr);
        refresh_calibration_ui(&snap, &view, &tr);
        refresh_target_lock_ui(&snap, &prefs, lock_paired, &view, &tr);
        g_hit_count = 0;
        for (int i = 0; i < MAX_TARGETS; i++) {
            if (g_dots[i] != NULL) lv_obj_add_flag(g_dots[i], LV_OBJ_FLAG_HIDDEN);
            if (g_labels[i] != NULL) lv_obj_add_flag(g_labels[i], LV_OBJ_FLAG_HIDDEN);
        }
        return;
    }

    lv_obj_remove_flag(g_img, LV_OBJ_FLAG_HIDDEN);
    lv_image_set_pivot(g_img, (int32_t)(snap.img_w / 2), (int32_t)(snap.img_h / 2));
    uint32_t lv_scale = (uint32_t)(tr.scale * 256.0f + 0.5f);
    if (lv_scale < 16) lv_scale = 16;
    lv_image_set_scale(g_img, lv_scale);
    /* LVGL positions the unscaled top-left; the pivot is the image centre. */
    float visual_cx = tr.img_left + (float)snap.img_w * tr.scale * 0.5f - view.view_x;
    float visual_cy = tr.img_top + (float)snap.img_h * tr.scale * 0.5f - view.view_y;
    int32_t cx = (int32_t)lroundf(visual_cx - (float)snap.img_w * 0.5f);
    int32_t cy = (int32_t)lroundf(visual_cy - (float)snap.img_h * 0.5f);
    lv_obj_set_pos(g_img, cx, cy);

    refresh_target_lock_ui(&snap, &prefs, lock_paired, &view, &tr);
    refresh_reticle_ui(prefs.reticle_mode, &snap, &view, &tr);
    refresh_calibration_ui(&snap, &view, &tr);

    /* ---- smart overlay (priority, density, off-screen and collision aware) ---- */
    bool validity_fresh = !snap.validity_seen || snap.solution_state == SOLVE_VAL_FRESH;
    bool overlay_on = !g_calibrating && snap.overlay_enabled && snap.overlay_valid &&
                      validity_fresh && snap.cam_w > 0 && snap.cam_h > 0 &&
                      snap.target_n > 0;
    static finder_overlay_placement_t placements[MAX_TARGETS];
    static finder_overlay_rect_t lock_keepouts[2];
    int lock_keepout_n = 0;
    if (g_lock_geom.marker_visible) {
        const float half = (float)FINDER_LOCK_BRACKET_HALF_PX + 2.0f;
        lock_keepouts[lock_keepout_n].x = g_lock_geom.marker_sx - half;
        lock_keepouts[lock_keepout_n].y = g_lock_geom.marker_sy - half;
        lock_keepouts[lock_keepout_n].w = half * 2.0f;
        lock_keepouts[lock_keepout_n].h = half * 2.0f;
        lock_keepout_n++;
        if (g_lock_geom.label_visible) {
            lock_keepouts[lock_keepout_n].x = (float)g_lock_geom.label_sx - 4.0f;
            lock_keepouts[lock_keepout_n].y = (float)g_lock_geom.label_sy - 4.0f;
            lock_keepouts[lock_keepout_n].w = (float)g_lock_geom.label_w + 8.0f;
            lock_keepouts[lock_keepout_n].h = (float)g_lock_geom.label_h + 8.0f;
            lock_keepout_n++;
        }
    }
    int placed = 0;
    if (overlay_on) {
        static finder_overlay_target_t in[MAX_TARGETS];
        static int in_source[MAX_TARGETS];
        int n = 0;
        for (int i = 0; i < snap.target_n && i < MAX_TARGETS; i++) {
            if (!snap.targets[i].show) {
                continue;
            }
            if (g_lock_view_cache.active && snap.targets[i].id[0] != '\0' &&
                strcasecmp(snap.targets[i].id, g_lock_view_cache.id) == 0) {
                /* Locked target is drawn by the dedicated highlight layer,
                 * never duplicated by normal overlay markers/labels. */
                continue;
            }
            memset(&in[n], 0, sizeof(in[n]));
            snprintf(in[n].name, sizeof(in[n].name), "%s", snap.targets[i].name);
            in[n].frame_x = snap.targets[i].x;
            in[n].frame_y = snap.targets[i].y;
            in[n].mag = snap.targets[i].mag;
            in[n].priority_rank = snap.targets[i].priority_rank;
            in[n].valid = true;
            in_source[n] = i;
            n++;
        }
        placed = finder_overlay_layout_avoiding(&view, in, n, prefs.overlay_density,
                                                lock_keepouts, lock_keepout_n,
                                                placements, MAX_TARGETS);
        /* Remap layout input index to the snap.targets[] index for hits. */
        for (int i = 0; i < placed && i < MAX_TARGETS; i++) {
            int si = placements[i].source_index;
            placements[i].source_index = (si >= 0 && si < n) ? in_source[si] : -1;
        }
    }
    for (int i = 0; i < MAX_TARGETS; i++) {
        bool marker_visible = false;
        bool label_visible = false;
        if (i < placed) {
            const finder_overlay_placement_t *pl = &placements[i];
            if (pl->show_marker) {
                float lx = pl->screen_x - view.view_x;
                float ly = pl->screen_y - view.view_y;
                lv_obj_set_pos(g_dots[i],
                               (int32_t)lroundf(lx - OVERLAY_MARKER_SIZE * 0.5f),
                               (int32_t)lroundf(ly - OVERLAY_MARKER_SIZE * 0.5f));
                marker_visible = true;
            }
            if (pl->show_label) {
                float lx = pl->label_x - view.view_x;
                float ly = pl->label_y - view.view_y;
                lv_obj_set_pos(g_labels[i], (int32_t)lroundf(lx), (int32_t)lroundf(ly));
                lv_label_set_text(g_labels[i], pl->name);
                label_visible = true;
            }
        }
        if (marker_visible) {
            lv_obj_remove_flag(g_dots[i], LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_add_flag(g_dots[i], LV_OBJ_FLAG_HIDDEN);
        }
        if (label_visible) {
            lv_obj_remove_flag(g_labels[i], LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_add_flag(g_labels[i], LV_OBJ_FLAG_HIDDEN);
        }
    }

    /* Rebuild touch-selection metadata from the current visible placements.
     * The locked target (when visible) is selectable for its detail popup;
     * normal overlay entries retain their stable catalog id. */
    g_hit_count = 0;
    if (!g_calibrating) {
        if (g_lock_view_cache.active && g_lock_geom.marker_visible &&
            g_hit_count < MAX_TARGETS + 1) {
            int hi = g_hit_count++;
            finder_lock_hit_target_t *ht = &g_hit_targets[hi];
            memset(ht, 0, sizeof(*ht));
            ht->has_marker = true;
            ht->marker_x = g_lock_geom.marker_sx;
            ht->marker_y = g_lock_geom.marker_sy;
            ht->has_label = g_lock_geom.label_visible;
            ht->label_x = (float)g_lock_geom.label_sx;
            ht->label_y = (float)g_lock_geom.label_sy;
            ht->label_w = (float)g_lock_geom.label_w;
            ht->label_h = (float)g_lock_geom.label_h;
            finder_hit_meta_t *hm = &g_hit_meta[hi];
            memset(hm, 0, sizeof(*hm));
            snprintf(hm->id, sizeof(hm->id), "%s", g_lock_view_cache.id);
            snprintf(hm->name, sizeof(hm->name), "%s", g_lock_view_cache.name);
            snprintf(hm->type, sizeof(hm->type), "%s", g_lock_view_cache.type);
            hm->mag = g_lock_view_cache.mag;
            hm->have_mag = g_lock_view_cache.have_mag;
            hm->locked = true;
        }
        for (int i = 0; i < placed; i++) {
            if (g_hit_count >= MAX_TARGETS + 1) {
                break;
            }
            const finder_overlay_placement_t *pl = &placements[i];
            if (pl->source_index < 0 || pl->source_index >= snap.target_n) {
                continue;
            }
            const target_t *t = &snap.targets[pl->source_index];
            if (t->id[0] == '\0') {
                continue;   /* selection requires stable catalog identity */
            }
            int hi = g_hit_count++;
            finder_lock_hit_target_t *ht = &g_hit_targets[hi];
            memset(ht, 0, sizeof(*ht));
            ht->has_marker = pl->show_marker;
            ht->marker_x = pl->screen_x;
            ht->marker_y = pl->screen_y;
            ht->has_label = pl->show_label;
            ht->label_x = pl->label_x;
            ht->label_y = pl->label_y;
            ht->label_w = pl->label_w;
            ht->label_h = pl->label_h;
            finder_hit_meta_t *hm = &g_hit_meta[hi];
            memset(hm, 0, sizeof(*hm));
            snprintf(hm->id, sizeof(hm->id), "%s", t->id);
            snprintf(hm->name, sizeof(hm->name), "%s", t->name);
            snprintf(hm->type, sizeof(hm->type), "%s", t->type);
            hm->mag = t->mag;
            hm->have_mag = t->has_mag;
            hm->locked = false;
        }
    }

#if FINDER_SIM_STOP_ENABLED
    /* Last step: the tick is done; STOP view is current again for the
     * key-scan task, refreshed and re-raised while visible so no modal
     * opened later in this tick covers it. */
    g_stop_view_hold = false;
    stop_ui_refresh();
    if (g_stop_view_valid && g_stop_view.drawn && g_stop_btn != NULL) {
        lv_obj_move_foreground(g_stop_btn);
    }
#endif
}

static bool s_usb_device_ok = false;

static void usb_device_init(void)
{
    s_usb_device_ok = false;
    const tinyusb_config_t tusb_cfg = TINYUSB_DEFAULT_CONFIG();
    esp_err_t err = tinyusb_driver_install(&tusb_cfg);
    if (err != ESP_OK) {
        ESP_LOGE(FINDER_TAG_APP, "tinyusb driver install failed: %s", esp_err_to_name(err));
        return;
    }
    const tinyusb_config_cdcacm_t acm_cfg = {
        .cdc_port = TINYUSB_CDC_ACM_0,
    };
    err = tinyusb_cdcacm_init(&acm_cfg);
    if (err != ESP_OK) {
        ESP_LOGE(FINDER_TAG_APP, "tinyusb cdcacm init failed: %s", esp_err_to_name(err));
        return;
    }
    s_usb_device_ok = true;
}

static void finder_log_heap(const char *stage)
{
    multi_heap_info_t int_info, dma_info, psram_info;
    heap_caps_get_info(&int_info, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    heap_caps_get_info(&dma_info, MALLOC_CAP_DMA);
    heap_caps_get_info(&psram_info, MALLOC_CAP_SPIRAM);
    char missing[128];
    finder_health_missing_summary(missing, sizeof(missing));
    ESP_LOGI(FINDER_TAG_APP,
             "heap %s int_free=%u int_min=%u int_largest=%u alloc_fail=%u "
             "dma_free=%u dma_min=%u dma_largest=%u "
             "psram_free=%u psram_min=%u psram_largest=%u missing=%s",
             stage,
             (unsigned)int_info.total_free_bytes,
             (unsigned)int_info.minimum_free_bytes,
             (unsigned)int_info.largest_free_block,
             (unsigned)finder_health_alloc_failure_count(),
             (unsigned)dma_info.total_free_bytes,
             (unsigned)dma_info.minimum_free_bytes,
             (unsigned)dma_info.largest_free_block,
             (unsigned)psram_info.total_free_bytes,
             (unsigned)psram_info.minimum_free_bytes,
             (unsigned)psram_info.largest_free_block,
             missing);
}

static void boot_fatal_screen(const char *text)
{
    ESP_LOGE(FINDER_TAG_APP, "boot fatal: %s", text);
    if (bsp_display_lock(200)) {
        lv_obj_t *scr = lv_screen_active();
        lv_obj_t *lbl = lv_label_create(scr);
        if (lbl != NULL) {
            lv_label_set_text(lbl, text);
            lv_obj_set_style_text_color(lbl, lv_color_hex(0xffffff), 0);
            lv_obj_center(lbl);
        }
        lv_obj_invalidate(scr);
        bsp_display_unlock();
    }
    (void)bsp_display_brightness_set(100);
    while (true) {
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}

void app_main(void)
{
    finder_health_init();
#if FINDER_SIM_STOP_ENABLED
    /* Phase 15R4 SIM-only observability: fixed in-memory counters + ring;
     * build id, boot reason and monotonic boot time; nothing in NVS. */
    esp_reset_reason_t obs_reason = esp_reset_reason();
    finder_obs_init(FINDER_FIRMWARE_ID " " __DATE__ " " __TIME__,
                    (uint32_t)obs_reason, esp_timer_get_time() / 1000);
    /* 15R4A-5: link generation 0 until usb_link.c publishes its first. */
    finder_obs_set_link_generation(0);
#endif
    /* Startup guard: display init keeps the LEDC backlight at 0%; do not turn
     * it up to full brightness (avoids a white boot flash). Clear to black,
     * load night prefs, build the themed UI, then restore the saved brightness
     * only after the first preview frame or a bounded timeout (update_ui). */
    ESP_ERROR_CHECK(bsp_display_start() != NULL ? ESP_OK : ESP_FAIL);
    ESP_ERROR_CHECK(bsp_display_brightness_set(0));

    /* Phase 14R1: small synchronization objects use static storage so boot
     * cannot lose them to internal-heap fragmentation. */
    s_state_lock = xSemaphoreCreateMutexStatic(&s_state_lock_storage);
    if (s_state_lock == NULL) {
        boot_fatal_screen("Boot error: state lock unavailable");
    }
    s_cmd_queue = xQueueCreateStatic(8, sizeof(ui_cmd_t), s_cmd_queue_items,
                                     &s_cmd_queue_storage);
    if (s_cmd_queue == NULL) {
        finder_health_mark_failed(FINDER_RES_CMD_TASK);
        ESP_LOGE(FINDER_TAG_APP, "cmd queue create failed");
    }
    s_frame_sem = xSemaphoreCreateBinaryStatic(&s_frame_sem_storage);
    /* R06: JPEG DMA input needs 16-byte alignment; native decoder output
     * buffer also needs cache-line (64-byte) alignment for its M2C sync. */
    s_jpeg_buf = heap_caps_aligned_alloc(16, JPEG_BUF_MAX, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    g_img_buf_a = heap_caps_aligned_alloc(64, PREVIEW_BUF_BYTES, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    g_img_buf_b = heap_caps_aligned_alloc(64, PREVIEW_BUF_BYTES, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    g_decode_buf = heap_caps_aligned_alloc(64, PREVIEW_BUF_BYTES, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (s_jpeg_buf == NULL || g_img_buf_a == NULL || g_img_buf_b == NULL ||
        g_decode_buf == NULL || s_frame_sem == NULL) {
        if (s_jpeg_buf == NULL) finder_health_note_alloc_failure();
        if (g_img_buf_a == NULL) finder_health_note_alloc_failure();
        if (g_img_buf_b == NULL) finder_health_note_alloc_failure();
        if (g_decode_buf == NULL) finder_health_note_alloc_failure();
        if (s_frame_sem == NULL) finder_health_note_alloc_failure();
        finder_health_mark_failed(FINDER_RES_PREVIEW_BUFFERS);
        ESP_LOGE(FINDER_TAG_APP, "PSRAM buffers allocation failed");
        if (s_jpeg_buf != NULL) { heap_caps_free(s_jpeg_buf); s_jpeg_buf = NULL; }
        if (g_img_buf_a != NULL) { heap_caps_free(g_img_buf_a); g_img_buf_a = NULL; }
        if (g_img_buf_b != NULL) { heap_caps_free(g_img_buf_b); g_img_buf_b = NULL; }
        if (g_decode_buf != NULL) { heap_caps_free(g_decode_buf); g_decode_buf = NULL; }
    } else {
        finder_health_set_ready(FINDER_RES_PREVIEW_BUFFERS, true);
    }
    memset(&s_state, 0, sizeof(s_state));
    s_state.mag_limit = FINDER_MAG_DEFAULT;

    if (bsp_display_lock(200)) {
        lv_obj_t *scr = lv_screen_active();
        lv_obj_set_style_bg_color(scr, lv_color_hex(0x000000), LV_PART_MAIN);
        lv_obj_set_style_bg_opa(scr, LV_OPA_COVER, LV_PART_MAIN);
        lv_obj_invalidate(scr);
        bsp_display_unlock();
    }
    vTaskDelay(pdMS_TO_TICKS(50));

    usb_link_set_bin_cb(on_bin);
    usb_device_init();
    if (!s_usb_device_ok) {
        finder_health_mark_failed(FINDER_RES_USB_LINK);
        ESP_LOGE(FINDER_TAG_APP, "USB device unavailable; link disabled");
    } else {
        esp_err_t link_err = usb_link_start();
        if (link_err != ESP_OK) {
            finder_health_mark_failed(FINDER_RES_USB_LINK);
            ESP_LOGE(FINDER_TAG_APP, "usb link start failed: %s", esp_err_to_name(link_err));
        }
    }
    if (finder_prefs_init() != ESP_OK) {
        ESP_LOGW(FINDER_TAG_APP, "display prefs init failed; using defaults");
    }
    finder_camera_init(&s_camera_model);
    camera_pref_load_into_model();
    finder_prefs_t boot_prefs;
    finder_prefs_get(&boot_prefs);
    g_theme = boot_prefs.theme <= FINDER_PREFS_THEME_MAX ? boot_prefs.theme
                                                          : FINDER_PREFS_DEFAULT_THEME;
    g_brightness = boot_prefs.brightness;

    finder_freshness_init(&s_freshness);
    ESP_ERROR_CHECK(bsp_display_lock(200) ? ESP_OK : ESP_ERR_TIMEOUT);
    build_ui();
    g_last_activity_tick = lv_tick_get();
    g_boot_ms = esp_timer_get_time() / 1000;
    g_boot_backlight_pending = true;
    lv_timer_create(update_ui, UI_TICK_MS, NULL);
    bsp_display_unlock();

#if FINDER_SIM_STOP_ENABLED
    /* Phase 15R1 SIM-only key-scan task: remembers short press edges for
     * update_ui (never writes USB, never triggers STOP on its own).  The
     * default build never creates it. */
    if (!s_stop_scan_started &&
        xTaskCreate(stop_scan_tick, "finder_stop_scan", STOP_SCAN_STACK_BYTES,
                    NULL, STOP_SCAN_PRIO, NULL) == pdPASS) {
        s_stop_scan_started = true;
        s_stop_scan_created = true;
    }
#endif
    bool cmd_created = false;
    if (s_cmd_queue != NULL) {
        if (xTaskCreate(cmd_task, "cmd", 8192, NULL, 4, NULL) != pdPASS) {
            finder_health_mark_failed(FINDER_RES_CMD_TASK);
            ESP_LOGE(FINDER_TAG_APP, "cmd task create failed");
        } else {
            cmd_created = true;
        }
    } else {
        finder_health_mark_failed(FINDER_RES_CMD_TASK);
    }
    /* Phase 14R1: response text moved to PSRAM, so the preview task stack fits
     * back in internal RAM without PSRAM flash-cache-disabled constraints. */
    bool preview_ok = finder_health_resource_ok(FINDER_RES_PREVIEW_BUFFERS) &&
                      finder_health_resource_ok(FINDER_RES_RESPONSE_POOL) &&
                      s_frame_sem != NULL;
    bool preview_created = false;
    if (preview_ok) {
        if (xTaskCreate(preview_task, "preview", 12288, NULL, 5, NULL) != pdPASS) {
            finder_health_mark_failed(FINDER_RES_PREVIEW_TASK);
            ESP_LOGE(FINDER_TAG_APP, "preview task create failed");
        } else {
            preview_created = true;
        }
    } else {
        finder_health_mark_failed(FINDER_RES_PREVIEW_TASK);
        ESP_LOGE(FINDER_TAG_APP, "preview task not started: buffers unavailable");
    }
    /* Tasks self-mark ready only after their own startup checks; wait a
     * bounded time so the boot log reflects actual readiness, not just a
     * successful create call. */
    for (int i = 0; i < 20; i++) {
        bool cmd_ready = !cmd_created ||
                         finder_health_resource_ok(FINDER_RES_CMD_TASK);
        bool preview_ready = !preview_created ||
                             finder_health_resource_ok(FINDER_RES_PREVIEW_TASK);
        if (cmd_ready && preview_ready) {
            break;
        }
        vTaskDelay(pdMS_TO_TICKS(5));
    }

    s_boot_init_done = true;
    finder_log_heap("ready");
    char missing[128];
    finder_health_missing_summary(missing, sizeof(missing));
    if (finder_health_critical_ready()) {
        ESP_LOGI(FINDER_TAG_APP, "%s %s ready (built %s %s, verbose logs %d, theme %u, brightness %u%%, missing=%s)",
                 FINDER_PRODUCT_NAME, FINDER_FIRMWARE_VERSION, __DATE__, __TIME__,
                 FINDER_VERBOSE_LOGS_ENABLED, (unsigned)g_theme, (unsigned)g_brightness,
                 missing);
    } else {
        ESP_LOGE(FINDER_TAG_APP, "%s %s NOT ready (built %s %s, missing=%s)",
                 FINDER_PRODUCT_NAME, FINDER_FIRMWARE_VERSION, __DATE__, __TIME__,
                 missing);
    }
    uint32_t heap_tick = 0;
    while (true) {
        vTaskDelay(pdMS_TO_TICKS(1000));
        heap_tick++;
        if (heap_tick == 5u || (heap_tick % 60u) == 0u) {
            finder_log_heap("state");
        }
    }
}
