/* 15R4A-4 bench API: what the Python ctypes driver in
 * tests/test_finder_ui_phase15r4a4.py may call in the host harness
 * (real firmware/main/main.c compiled against the LVGL stand-in). */
#pragma once
#include <stdint.h>
#include <stdbool.h>
typedef struct _lv_obj_t lv_obj_t;

/* virtual clock / timers */
int64_t p15_now_us(void);
void p15_advance_us(int64_t us);
void p15_set_now_us(int64_t us);
void p15_lvgl_init(void);
int p15_run_timers(void);
void p15_timer_set_paused(int idx, int paused);
int p15_timer_count(void);
void p15_set_touch(int n, const int *xs, const int *ys);

/* boot + firmware state */
void p15_note_brightness(int pct);
extern int g_p15_brightness_calls;
extern int g_p15_brightness_last;
extern int g_p15_lvgl_errors;
extern char g_p15_lvgl_error[256];

typedef struct {
    uint8_t kind;
    uint8_t index;
    uint16_t gen;
} p15_ui_cmd_t;
int p15_queue_depth(void);
int p15_queue_pop(p15_ui_cmd_t *out);
void p15_harness_mark_tasks_ready(void);
void p15_dispatch_ui_cmd(p15_ui_cmd_t *cmd);
void p15_set_ui_pending(int v);
void p15_set_boot_init_done(int v);
void p15_set_sim_stop(int stop_available, int stop_state, int stop_active,
                      uint32_t stop_generation, int stop_press_ok);
void p15_set_link(int state, int secret);
int p15_usb_link_stop_press_calls(void);
int p15_usb_link_stop_ui_observed_calls(void);
int p15_usb_link_request_count(void);
const char *p15_usb_link_last_path(void);
const char *p15_usb_link_last_body(void);
void p15_usb_resp_reset(void);
void p15_usb_set_default(int status, const char *body);
void p15_usb_push_response(int status, const char *body);
void p15_usb_set_body_cap(int cap);
void p15_usb_clear_log(void);
int p15_usb_log_count(void);
const char *p15_usb_log_get(int i);
int p15_usb_pending_status(void);
void p15_usb_link_reset(void);

/* state accessors (the firmware app_state_t is opaque to the host) */
void p15_state_set_image(int img_w, int img_h, int cam_w, int cam_h);
void p15_state_set_rot(int rot, int flip_h, int flip_v);
void p15_state_set_zoom(float zoom, float pan_x, float pan_y);
void p15_state_set_optics(const char *profile_id, float axis_x, float axis_y,
                          int calibrated, int geometry_valid);
void p15_state_set_calibrating_geometry(int frame_w, int frame_h, int geom_changed);
void p15_state_set_message(const char *msg);
void p15_state_set_overlay(int enabled, int valid, int target_count);
void p15_state_set_target(int idx, const char *id, const char *name, const char *type,
                          float x, float y, float mag, int priority_rank, int show);
void p15_state_set_validity(int seen, int state, const char *solution_id);
void p15_state_set_solve_text(const char *text);
void p15_state_set_lock(const char *id, const char *name, const char *type, int active);
void p15_state_set_lens(const char *profile_id, float focal, float pix, float fw, float fh);
void p15_state_set_angular(float fov_w, float arcsec_px, int valid);
void p15_state_dump(char *out, int n);
void p15_state_reset_like_boot(void);
void p15_ui_state_dump(char *out, int n);

/* firmware UI entry points (real functions) */
void app_main(void);
void p15_build_ui_only(void);
void p15_stop_layout_apply_now(void);
void p15_toggle_immersive(void);
void p15_single_tap(int x, int y);
void p15_tick(void);
int p15_preview_point_allowed(int x, int y);
int p15_build_view(float *out /* 16 floats: view_x,view_y,view_w,view_h,zoom,pan_x,pan_y,src_w,src_h,frame_w,frame_h,axis_x,axis_y,scale,img_left,img_top */);
int p15_calibration_enter(void);
int p15_calibration_pick(int x, int y);
int p15_calibration_save(void);
void p15_calibration_exit(int restore);
int p15_calibrating(void);
void p15_cal_status(float *out4);   /* g_cal_x, g_cal_y, g_cal_frame_w, g_cal_frame_h */
void p15_get_pan(float *px, float *py);
void p15_get_zoom(float *z);
void p15_get_view_h(int *v);
void p15_set_pan(float px, float py);
void p15_optics_handle_request(void);
void p15_optics_refresh_cmd(void);
void p15_optics_op_cmd(void);
void p15_optics_req_clear_inflight(void);
void p15_optics_pending_request(void *out);
void p15_optics_refresh_cmd_ungated(void);
void p15_harness_mark_pool_ready(void);
int p15_optics_done_seq(void);
int p15_optics_done_ok(void);
void p15_set_view_rot(int rot);
void p15_set_view_flip(int fh, int fv);
void p15_set_reticle_mode(int mode);
void p15_set_overlay_enabled(int en);
void p15_apply_zoom(float z);
void p15_reset_view(void);
void p15_close_all_modals(void);
int p15_modal_any_open(void);
void p15_open_settings(void);
void p15_sync_start_open(void);
int p15_sync_modal_visible(void);
int p15_sync_confirm_tap(int x, int y);
void p15_sync_ui_refresh_pub(void);
void p15_stop_ui_refresh_pub(void);
int p15_stop_view_label(char *out, int n);
int p15_stop_view_drawn(void);
int p15_sync_entry_tap(int x, int y);
void p15_fire_event(int id, int code);
int p15_set_view_modal_open(int open);
void p15_set_alignment_page(int open);
void p15_set_sys_page(int open);
void p15_set_overlay_page(int open);
void p15_set_param_page(int kind);

/* LVGL stand-in tree inspection */
typedef struct {
    int id;
    int kind;
    int parent_id;
    int x, y, w, h;        /* absolute screen coords (LVGL coords: x..x+w-1) */
    int lx, ly;            /* local coords relative to parent */
    uint32_t flags;
    uint8_t bg_opa;
    uint8_t opa;
    uint32_t bg_color;
    int has_bg_color;
    int visible;            /* self and all ancestors not HIDDEN */
    int clickable;          /* CLICKABLE flag and visible */
    int child_index;        /* index in parent's child list (z order) */
    int nchild;
    int clipped_by_parent;  /* object rect extends past a clip ancestor */
    char text[128];
    int root;               /* 0 screen tree, 1 layer_top, 2 layer_sys */
} p15_obj_info_t;
int p15_obj_count(void);
int p15_obj_get(int idx, p15_obj_info_t *out);
int p15_obj_index_of(int id);
typedef struct {
    int id;
    int kind;
    char role[32];
} p15_named_t;
int p15_find_by_role(const char *role);
int p15_role_count(void);
int p15_role_get(int i, p15_named_t *out);
int p15_hit_test(int x, int y);
int p15_obj_fire_event(int id, int code);
void p15_q_add(const char *match, int status, const char *body);
int p15_q_take(const char *path, const char *body, char *out, size_t cap, int *status);

void p15_set_screen(int w, int h);

/* calibration-store (adapter) export hook */
int p15_optics_save_http_status(int http_status, const char *body_json);

int p15_obj_id(const lv_obj_t *o);
void p15_hitcheck_install(int enable);
void p15_hitcheck_reset(void);
extern int g_p15_hitcheck_checks, g_p15_hitcheck_mismatch;
int p15_hitcheck_status(int *mism, int *checks, char *first);
extern char g_p15_hitcheck_first[512];

/* 15R4B-3 host-only STOP render probe (bench_glue.c; test fixture only):
 * one record per product finder_stop_view_eval() call made by the real
 * stop_ui_refresh() (host monotonic clock at the judgement, evaluated
 * state/availability/in-flight, evaluated label).  Used to locate the first
 * UI feedback inside the simulated press-to-stop chain. */
int p15_bench_stop_render_count(void);
void p15_bench_reset_stop_render(void);
int64_t p15_bench_stop_render_ns_at(int i);
int p15_bench_stop_render_state_at(int i);
int p15_bench_stop_render_inflight_at(int i);
int p15_bench_stop_render_avail_at(int i);
/* label text copied into a caller buffer (NUL-terminated) */
int p15_bench_stop_render_label_at(int i, char *out, int n);
/* 15R4B-7: the shared host measurement clock (p15_host_clock.h): the
 * Python press stamp and the C render probe read this one function, so the
 * (probe - press) difference is measured on one clock on every host. */
int64_t p15_bench_host_clock_ns(void);
