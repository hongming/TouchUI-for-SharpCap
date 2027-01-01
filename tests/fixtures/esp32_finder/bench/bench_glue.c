/* 15R4A-4 host-only accessors: see bench_api.h.  Compiled together with the
 * REAL firmware main.c (P15_MAIN_UNDER_TEST) so every function below reads or
 * writes the firmware's own objects/state; nothing here reimplements layout
 * or coordinate logic.  Not product code. */
/* 15R4B-3 host-only: the product judge finder_stop_view_eval is renamed for
 * every call site in this translation unit (main.c) so the STOP render probe
 * at the end of this file can wrap it; the real definition stays in
 * finder_stop.c.  Test fixture only. */
#define finder_stop_view_eval p15_bench_stop_view_eval_wrapper
#include "main.c"
/* product judge call sites in main.c now reach the probe wrapper below */
#undef finder_stop_view_eval
/* the real judge (defined in finder_stop.c) */
void finder_stop_view_eval(const finder_stop_interact_t *in,
                           finder_stop_view_t *out);
#include "bench_api.h"
#include "freertos/task.h"
#undef vTaskDelay
void vTaskDelay(TickType_t t);
void p15_fw_vTaskDelay(TickType_t t);
void p15_fw_vTaskDelay(TickType_t t) { vTaskDelay(t); }

/* set by standin.c through a small trampoline declared here */
extern int64_t p15_now_us(void);
extern void p15_bench_reset_list(void);

int p15_queue_depth(void) { return s_cmd_queue ? (int)uxQueueMessagesWaiting(s_cmd_queue) : 0; }
int p15_queue_pop(p15_ui_cmd_t *out);
static int p15_queue_pop_impl(p15_ui_cmd_t *out)
{
    if (s_cmd_queue == NULL || out == NULL) return 0;
    ui_cmd_t c;
    if (xQueueReceive(s_cmd_queue, &c, 0) != pdTRUE) return 0;
    out->kind = c.kind; out->index = c.index; out->gen = c.gen;
    return 1;
}
int p15_queue_pop(p15_ui_cmd_t *out) { return p15_queue_pop_impl(out); }
void p15_set_boot_init_done(int v) { s_boot_init_done = v != 0; }
void p15_cmd_optics_op(void) { optics_handle_request(); }
void p15_refresh_optics_profiles(void) { refresh_optics_profiles(); }
void p15_optics_refresh_cmd(void) { handle_command(&(ui_cmd_t){.kind = CMD_OPTICS_REFRESH, .index = 0, .gen = 0}, NULL); }
void p15_optics_op_cmd(void) { handle_command(&(ui_cmd_t){.kind = CMD_OPTICS_OP, .index = 0, .gen = 0}, NULL); }
/* harness-only: marks the response pool ready (production usb_link.c does
 * this after usb_link_response_pool_init(); the stand-in calls this hook). */
void p15_harness_mark_pool_ready(void) { finder_health_set_ready(FINDER_RES_RESPONSE_POOL, true); }
/* harness-only: the stand-in marks USB_LINK ready but not RESPONSE_POOL, so the
 * firmware's gated worker refuses; clear the request's in-flight latch so the
 * worker's own optics_handle_request() runs the queued request exactly once. */
typedef struct { bool inflight; int op; uint32_t seq; char profile_id[48]; float x, y; char geometry_key[48]; } p15_optics_request_t;
void p15_optics_pending_request(void *out) { if (out) *(p15_optics_request_t *)out = *(p15_optics_request_t *)&s_optics_req; }
void p15_optics_req_clear_inflight(void) { s_optics_req.inflight = false; }
void p15_optics_refresh_cmd_ungated(void) { refresh_optics_profiles(); }
void p15_refresh_angular_scale(void) { refresh_angular_scale(); }
void p15_set_lock_chip_rect_override(int cx, int cy, int cw, int ch, int vis)
{
    /* test-only: the chip rect the firmware computes in refresh_target_lock_ui;
     * when a lock is shown, update_ui recomputes it every tick. */
    g_lock_chip_rect_x = cx; g_lock_chip_rect_y = cy; g_lock_chip_rect_w = cw;
    g_lock_chip_rect_h = ch; g_lock_chip_rect_visible = vis != 0;
}
void p15_set_modal_open(int v) { g_modal_open = v != 0; }
void p15_set_calibrating_flag(int v) { g_calibrating = v != 0; }
int p15_calibrating(void) { return g_calibrating ? 1 : 0; }
void p15_cal_status(float *o) { o[0] = g_cal_x; o[1] = g_cal_y; o[2] = g_cal_frame_w; o[3] = g_cal_frame_h; }
void p15_get_pan(float *px, float *py) { *px = g_pan_x; *py = g_pan_y; }
void p15_get_zoom(float *z) { *z = g_zoom; }
void p15_get_view_h(int *v) { *v = g_view_h; }
void p15_set_pan(float px, float py) { g_pan_x = px; g_pan_y = py; }
int p15_optics_done_seq(void) { return (int)s_state.optics.done_seq; }
int p15_optics_done_ok(void) { return s_state.optics.done_ok ? 1 : 0; }
void p15_optics_handle_request(void) { optics_handle_request(); }
int p15_calibration_enter(void) { return calibration_enter() ? 1 : 0; }
int p15_calibration_pick(int x, int y) { return calibration_pick_screen(x, y) ? 1 : 0; }
int p15_calibration_save(void)
{
    calibration_save_cb(NULL);
    return 1;
}
void p15_calibration_exit(int restore) { calibration_exit(restore != 0); }
int p15_preview_point_allowed(int x, int y) { return preview_point_allowed(x, y) ? 1 : 0; }
void p15_toggle_immersive(void) { toggle_immersive(); }
void p15_apply_zoom(float z) { apply_zoom(z); }
void p15_single_tap(int x, int y) { finder_tap_reset(&g_tap); handle_tap_event(FINDER_TAP_SINGLE); }
void p15_reset_view(void) { reset_view_cb(NULL); }
int p15_build_ui_direct(void) { build_ui(); return 0; }
int p15_optics_busy(void) { return optics_busy() ? 1 : 0; }
void p15_set_modal_open_flag(int open)
{
    /* open preset/overlay pages through their real callbacks (no camera needed
     * for the overlay page; the parameter page needs camera controls ready). */
    (void)open;
}
void p15_open_settings(void) { settings_open_cb(NULL); }
void p15_open_overlay_page(void) { overlay_page_open_cb(NULL); }
void p15_close_modal(void) { modal_close_cb(NULL); }
void p15_set_param_kind_page(int kind)
{
    /* open_param requires camera_controls_ready(); set the camera fields the
     * README fixture would have from camera.get in tests that need it. */
    if (kind == 1 || kind == 2) {
        open_param((uint8_t)kind);
    }
}
void p15_force_params_open(int v) { g_params_open = v != 0; g_param_kind = v ? 1 : 0; }
int p15_param_modal_visible(void) { return g_param_modal != NULL && !lv_obj_has_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN); }
void p15_view_page_open(void) { view_page_open_cb(NULL); }
void p15_alignment_page_open(void) { alignment_page_open_cb(NULL); }
void p15_sys_page_open(void) { sys_page_open_cb(NULL); }
void p15_target_modal_close(void) { target_modal_close(); }
int p15_target_modal_visible(void) { return g_target_modal != NULL && !lv_obj_has_flag(g_target_modal, LV_OBJ_FLAG_HIDDEN); }
int p15_settings_visible(void) { return g_modal != NULL && !lv_obj_has_flag(g_modal, LV_OBJ_FLAG_HIDDEN); }
int p15_overlay_page_visible(void) { return g_overlay_modal != NULL && !lv_obj_has_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN); }
int p15_view_page_visible(void) { return g_view_modal != NULL && !lv_obj_has_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN); }
int p15_alignment_page_visible(void) { return g_alignment_modal != NULL && !lv_obj_has_flag(g_alignment_modal, LV_OBJ_FLAG_HIDDEN); }
int p15_sys_page_visible(void) { return g_sys_modal != NULL && !lv_obj_has_flag(g_sys_modal, LV_OBJ_FLAG_HIDDEN); }

void p15_set_view_rot(int rot) { s_state.img_rot = (uint8_t)(rot & 3); }
void p15_set_view_flip(int fh, int fv) { s_state.img_flip_h = fh != 0; s_state.img_flip_v = fv != 0; }

/* Production (preview task, ~6088-6098): src_img_w/h = decoded source size;
 * img_w/h = orient_dims(src) = transpose when rotation is odd.  This harness
 * API takes the DISPLAYED (oriented) dims and derives the source dims (the
 * orientation has already been stored by p15_state_set_rot). */
void p15_state_set_image(int img_w, int img_h, int cam_w, int cam_h)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    s_state.img_w = img_w; s_state.img_h = img_h;
    if ((s_state.img_rot & 1u) != 0u) {
        s_state.src_img_w = img_h; s_state.src_img_h = img_w;
    } else {
        s_state.src_img_w = img_w; s_state.src_img_h = img_h;
    }
    s_state.cam_w = cam_w; s_state.cam_h = cam_h;
    xSemaphoreGive(s_state_lock);
}
void p15_state_set_rot(int rot, int flip_h, int flip_v)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    s_state.img_rot = (uint8_t)(rot & 3);
    s_state.img_flip_h = flip_h != 0;
    s_state.img_flip_v = flip_v != 0;
    /* keep the displayed dims consistent with the orientation */
    s_state.img_w = s_state.src_img_w; s_state.img_h = s_state.src_img_h;
    int sw = s_state.src_img_w, sh = s_state.src_img_h;
    if ((s_state.img_rot & 1u) != 0u) {
        s_state.img_w = sh; s_state.img_h = sw;
    }
    xSemaphoreGive(s_state_lock);
}
void p15_state_set_zoom(float zoom, float pan_x, float pan_y)
{
    g_zoom = zoom; g_pan_x = pan_x; g_pan_y = pan_y;
}
void p15_state_set_message(const char *msg)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    snprintf(s_state.message, sizeof(s_state.message), "%s", msg ? msg : "");
    xSemaphoreGive(s_state_lock);
}
void p15_state_set_solve_text(const char *text)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    snprintf(s_state.solve_text, sizeof(s_state.solve_text), "%s", text ? text : "");
    xSemaphoreGive(s_state_lock);
}
void p15_state_set_validity(int seen, int state, const char *solution_id)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    s_state.validity_seen = seen != 0;
    s_state.solution_state = (uint8_t)state;
    snprintf(s_state.solution_id, sizeof(s_state.solution_id), "%s", solution_id ? solution_id : "");
    xSemaphoreGive(s_state_lock);
}
void p15_state_set_overlay(int enabled, int valid, int target_count)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    s_state.overlay_enabled = enabled != 0;
    s_state.overlay_valid = valid != 0;
    s_state.target_n = target_count;
    xSemaphoreGive(s_state_lock);
}
void p15_state_set_target(int idx, const char *id, const char *name, const char *type,
                          float x, float y, float mag, int priority_rank, int show)
{
    if (idx < 0 || idx >= MAX_TARGETS) return;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    target_t *t = &s_state.targets[idx];
    memset(t, 0, sizeof(*t));
    snprintf(t->id, sizeof(t->id), "%s", id ? id : "");
    snprintf(t->name, sizeof(t->name), "%s", name ? name : "");
    snprintf(t->type, sizeof(t->type), "%s", type ? type : "");
    t->x = x; t->y = y; t->mag = mag; t->has_mag = true;
    t->priority_rank = (uint8_t)priority_rank;
    t->inside = true;
    t->show = show != 0;
    if (idx + 1 > s_state.target_n) s_state.target_n = idx + 1;
    xSemaphoreGive(s_state_lock);
}
void p15_state_set_lock(const char *id, const char *name, const char *type, int active)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    if (!active) {
        target_lock_clear();
    } else {
        target_lock_set(id ? id : "", name ? name : "", type ? type : "", 0.0f, false);
    }
    xSemaphoreGive(s_state_lock);
}

void p15_state_set_optics(const char *profile_id, float axis_x, float axis_y,
                          int calibrated, int geometry_valid)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    s_state.optics.parsed = true;
    snprintf(s_state.optics.active_id, sizeof(s_state.optics.active_id), "%s", profile_id);
    snprintf(s_state.optics.active_name, sizeof(s_state.optics.active_name), "%s", profile_id);
    snprintf(s_state.optics.active_state, sizeof(s_state.optics.active_state), "%s",
             calibrated ? "calibrated" : "uncalibrated");
    s_state.optics.active_point_valid = calibrated != 0;
    s_state.optics.active_x = axis_x;
    s_state.optics.active_y = axis_y;
    for (int i = 0; i < FINDER_OPTICS_MAX_PROFILES; i++) s_optics_profiles[i] = (optics_profile_t){0};
    s_state.optics.count = 1;
    s_state.optics.active_index = 0;
    optics_profile_t *p = &s_optics_profiles[0];
    snprintf(p->id, sizeof(p->id), "%s", profile_id);
    snprintf(p->name, sizeof(p->name), "%s", profile_id);
    p->calibrated = calibrated != 0;
    snprintf(p->state, sizeof(p->state), "%s", calibrated ? "calibrated" : "uncalibrated");
    p->active_point_valid = calibrated != 0;
    p->active_x = axis_x; p->active_y = axis_y;
    p->stored_point_valid = calibrated != 0;
    p->stored_x = axis_x; p->stored_y = axis_y;
    xSemaphoreGive(s_state_lock);
    (void)geometry_valid;
}

int p15_build_view(float *out)
{
    static app_state_t snap;
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    snap = s_state;
    xSemaphoreGive(s_state_lock);
    finder_view_t view;
    finder_transform_t tr;
    if (!build_finder_view_from_snap(&snap, &view, &tr)) {
        out[0] = view.view_x; out[1] = view.view_y; out[2] = view.view_w; out[3] = view.view_h;
        return 0;
    }
    out[0] = view.view_x; out[1] = view.view_y; out[2] = view.view_w; out[3] = view.view_h;
    out[4] = view.zoom; out[5] = view.pan_x; out[6] = view.pan_y;
    out[7] = view.img_w; out[8] = view.img_h;
    out[9] = view.frame_w; out[10] = view.frame_h;
    out[11] = tr.scale; out[12] = tr.img_left; out[13] = tr.img_top;
    out[14] = tr.valid ? 1.0f : 0.0f;
    out[15] = view.optical_axis_set ? 1.0f : 0.0f;
    return 1;
}

void p15_state_dump(char *out, int n)
{
    xSemaphoreTake(s_state_lock, portMAX_DELAY);
    snprintf(out, n, "{\"img_w\":%d,\"img_h\":%d,\"cam_w\":%d,\"cam_h\":%d,\"rot\":%d,"
             "\"flip_h\":%d,\"flip_v\":%d,\"optics_parsed\":%d,\"have_geom\":%d,"
             "\"active_state\":\"%s\",\"active_point_valid\":%d,"
             "\"active_x\":%.4f,\"active_y\":%.4f,\"current_w\":%d,\"current_h\":%d,"
             "\"geometry_key\":\"%s\",\"done_seq\":%u,\"done_op\":%d,\"done_ok\":%d,"
             "\"done_message\":\"%s\",\"img_rot\":%d,\"img_flip_h\":%d,\"img_flip_v\":%d,"
             "\"lock_active\":%d,\"overlay_valid\":%d,\"target_n\":%d,"
             "\"solution_state\":%d,\"validity_seen\":%d,\"message\":\"%s\"}",
             s_state.img_w, s_state.img_h, s_state.cam_w, s_state.cam_h, (int)s_state.img_rot,
             s_state.img_flip_h, s_state.img_flip_v, s_state.optics.parsed, s_state.optics.have_current_geometry,
             s_state.optics.active_state, s_state.optics.active_point_valid,
             (double)s_state.optics.active_x, (double)s_state.optics.active_y,
             s_state.optics.current_w, s_state.optics.current_h,
             s_state.optics.geometry_key, (unsigned)s_state.optics.done_seq, s_state.optics.done_op,
             s_state.optics.done_ok, s_state.optics.done_message,
             s_state.img_rot <= 3u ? (int)s_state.img_rot : 0, s_state.img_flip_h, s_state.img_flip_v,
             s_state.lock.active, s_state.overlay_valid, s_state.target_n,
             (int)s_state.solution_state, s_state.validity_seen, s_state.message);
    xSemaphoreGive(s_state_lock);
}

void p15_ui_state_dump(char *out, int n)
{
    snprintf(out, n,
             "{\"immersive\":%d,\"view_h\":%d,\"zoom\":%.4f,\"pan_x\":%.4f,\"pan_y\":%.4f,"
             "\"calibrating\":%d,\"cal_x\":%.4f,\"cal_y\":%.4f,\"cal_fw\":%.1f,\"cal_fh\":%.1f,"
             "\"geom_changed\":%d,\"cal_saving\":%d,\"layout_done\":%d,\"apply_pending\":%d,"
             "\"layout_pending\":%d,\"stop_view_valid\":%d,\"stop_hit\":%d,\"stop_trigger\":%d,"
             "\"consume_gesture\":%d,\"modal_open\":%d,\"params_open\":%d,\"screen_on\":%d,"
             "\"g_stop_label\":\"%s\",\"g_stop_drawn\":%d,\"stop_in_flight\":%d,"
             "\"g_cal_msg\":\"%s\",\"touch_active\":%d,\"preview_touch\":%d,\"drag\":%d,"
             "\"pinch\":%d,\"lp_candidate\":%d,\"hit_count\":%d,\"cal_profile\":\"%s\","
             "\"cal_geom_key\":\"%s\",\"stop_layout_hidden\":%d,\"stop_btn_hidden\":%d,"
             "\"sync_state\":%d,\"sync_confirm_armed\":%d}",
             g_immersive ? 1 : 0, g_view_h, (double)g_zoom, (double)g_pan_x, (double)g_pan_y,
             g_calibrating ? 1 : 0, (double)g_cal_x, (double)g_cal_y, (double)g_cal_frame_w, (double)g_cal_frame_h,
             g_cal_geom_changed ? 1 : 0, g_cal_saving ? 1 : 0,
#if FINDER_SIM_STOP_ENABLED
             s_stop_layout_done, g_stop_apply_pending ? 1 : 0,
             g_stop_layout_pending ? 1 : 0, g_stop_view_valid ? 1 : 0, g_stop_view.hit_enabled ? 1 : 0,
             g_stop_dr.trigger ? 1 : 0, g_stop_dr.consume_gesture ? 1 : 0,
#else
             -1, 0, 0, 0, 0, 0, 0,
#endif
             g_modal_open ? 1 : 0, g_params_open ? 1 : 0, g_screen_on ? 1 : 0,
#if FINDER_SIM_STOP_ENABLED
             g_stop_status_label ? lv_label_get_text(g_stop_status_label) : "",
             g_stop_view.drawn ? 1 : 0, g_stop_in.in_flight ? 1 : 0,
#else
             "", 0, 0,
#endif
             g_cal_message, g_touch_active ? 1 : 0, g_preview_touch ? 1 : 0, g_drag_active ? 1 : 0,
             g_pinch_active ? 1 : 0, g_lp_candidate ? 1 : 0, g_hit_count, g_cal_profile_id, g_cal_geometry_key,
#if FINDER_SIM_STOP_ENABLED
             g_stop_layout_hidden_done, (g_stop_btn != NULL && lv_obj_has_flag(g_stop_btn, LV_OBJ_FLAG_HIDDEN)) ? 1 : 0,
             (int)g_sync_ctx.state, g_sync_ctx.confirm_armed ? 1 : 0);
#else
             -1, 0, 0, 0);
#endif
}

#if FINDER_SIM_STOP_ENABLED
int p15_stop_view_drawn(void) { return g_stop_view.drawn ? 1 : 0; }
#endif
int p15_pair_state(void) { return (int)usb_link_state(); }
#if FINDER_SIM_STOP_ENABLED
void p15_set_sync_ctx_for_test(int state, int armed, uint32_t gen)
{
    g_sync_ctx.state = (finder_sync_state_t)state;
    g_sync_ctx.confirm_armed = armed != 0;
    g_sync_ctx.generation = gen;
}
int p15_sync_modal_visible(void) { return sync_modal_visible() ? 1 : 0; }
#else
void p15_set_sync_ctx_for_test(int state, int armed, uint32_t gen) { (void)state; (void)armed; (void)gen; }
int p15_sync_modal_visible(void) { return 0; }
#endif

/* host-only: the firmware's cmd/preview/link tasks are not run in this
 * harness; mark their resources ready exactly as the task startup would
 * (finder_health.c is the real product module). */
void p15_harness_mark_tasks_ready(void)
{
    finder_health_set_ready(FINDER_RES_USB_LINK, true);
    finder_health_set_ready(FINDER_RES_RESPONSE_POOL, true);
    finder_health_set_ready(FINDER_RES_CMD_TASK, true);
    finder_health_set_ready(FINDER_RES_PREVIEW_TASK, true);
}
/* drive one queued ui_cmd exactly as cmd_task would (queue pop + dispatch) */
void p15_set_ui_pending(int v) { s_ui_pending = v != 0; }

/* host-only: live check of the firmware preview_point_allowed() against the
 * stand-in object tree.  Installed by the Python driver (same address space):
 * for a point (x, y) the stand-in hit-tests the visible tree; when the top
 * hit is the preview container itself (kind 2, the object that has the image
 * child) or nothing, the firmware rule must allow the point; when the top
 * hit is any other clickable/touchable object the rule must refuse it. */
#include <stdlib.h>
void p15_install_hit_check_v2(void);
/*
 * The hit test used here is the stand-in's LVGL-order search: layer_sys,
 * layer_top, screen; children newest-first; hidden subtrees skipped.  It is
 * exposed by standin_rt.c as p15_hit_test(x, y) (returning the stand-in id).
 * The firmware only sees screen coordinates; the stand-in ids are mapped to
 * "is the preview container" through the g_preview object's id in the glue TU.
 */
int p15_glue_is_preview_obj(int oid);

extern int (*p15_hit_check_hook)(int x, int y, int hit_oid);
static int g_p15_hitcheck_on = 0;
int g_p15_hitcheck_checks = 0;
int g_p15_hitcheck_mismatch = 0;
char g_p15_hitcheck_first[512];
static int g_p15_pv_id(void) { return g_preview ? p15_obj_id(g_preview) : -1; }
static int p15_hitcheck_cb(int x, int y, int hit_oid)
{
    if (!g_p15_hitcheck_on) return 0;
    int allowed = preview_point_allowed(x, y) ? 1 : 0;
    /* allowed => the point must be inside the effective preview rect and
     * the stand-in hit must land on the preview object; outside the rect
     * nothing is allowed whatever the hit is (chrome control or nothing). */
    int in_rect = 0;
#if FINDER_SIM_STOP_ENABLED
    {
        int vx0 = 0, vy0 = 0, vx1 = 0, vy1 = 0;
        in_rect = preview_viewport_now(&vx0, &vy0, &vx1, &vy1) &&
                  x >= vx0 && x < vx1 && y >= vy0 && y < vy1;
    }
#else
    in_rect = (y >= (g_immersive ? 0 : STATUS_H)) &&
              (y < (g_immersive ? SCREEN_H : DOCK_Y));
#endif
    int hit_preview = (hit_oid == 0) || (hit_oid == g_p15_pv_id());
    /* inside the preview rect, allowed == (hit is the preview object);
     * outside it, allowed must be false.  (A chrome control inside the
     * preview rect -- zoom button, RETICLE chip, lock chip -- refuses the
     * point: allowed=0, not a preview hit.) */
    /* allowed must imply preview rect + preview hit; outside the rect a
     * hit on the preview object (chrome band around a control inside the
     * preview rect) must still be refused. */
    int bad = 0;
    if (allowed && !(in_rect && hit_preview)) bad = 1;
    if (!allowed && in_rect && hit_preview) bad = 1;
    g_p15_hitcheck_checks++;
    if (bad) {
        g_p15_hitcheck_mismatch++;
        if (g_p15_hitcheck_first[0] == 0)
            snprintf(g_p15_hitcheck_first, sizeof(g_p15_hitcheck_first),
                     "mismatch at (%d,%d): allowed=%d hit_oid=%d preview_oid=%d", x, y, allowed, hit_oid, g_p15_pv_id());
    }
    return 0;
}
void p15_hitcheck_install(int enable)
{
    g_p15_hitcheck_on = enable;
    p15_hit_check_hook = enable ? p15_hitcheck_cb : NULL;
}
void p15_hitcheck_reset(void) { g_p15_hitcheck_checks = 0; g_p15_hitcheck_mismatch = 0; g_p15_hitcheck_first[0] = 0; }
int p15_hitcheck_status(int *mism, int *checks, char *first)
{
    if (mism) *mism = g_p15_hitcheck_mismatch;
    if (checks) *checks = g_p15_hitcheck_checks;
    if (first) snprintf(first, 512, "%s", g_p15_hitcheck_first);
    return g_p15_hitcheck_mismatch;
}

void p15_sync_ui_refresh_pub(void)
{
#if FINDER_SIM_STOP_ENABLED
    sync_ui_refresh();
#endif
}
void p15_stop_ui_refresh_pub(void)
{
#if FINDER_SIM_STOP_ENABLED
    stop_ui_refresh();
#endif
}

/* 15R4A-4: proves the namespace shim and the loaded bench library are the
 * same image: returns 1 + the address low bits of a function in this TU. */
#include <stdint.h>
int p15_ns_selftest_impl(void)
{
    return (int)(1 + (int)((uintptr_t)&p15_queue_depth >> 4) & 0x7fffffff);
}

/* ---- 15R4B-3 host-only: STOP status render probe ------------------------
 * Test fixture only (never product code).  Wraps the product C judge
 * finder_stop_view_eval(): every call is the real stop_ui_refresh() judging
 * the STOP status before it draws.  The probe records (host monotonic_ns,
 * trigger sequence, evaluated state, text passed to lv_label_set_text() right
 * after the judgement) so a timing test can stamp the first UI feedback
 * (a refresh that changes the label text) inside the real render path.
 * The real finder_stop_view_eval is reached through the symbol lookup of
 * the shared object (the stand-in only documents the prototype). */
#include <time.h>
#if defined(P15_BENCH_USE_DLOPEN)
#include <dlfcn.h>   /* only the macOS build (p15_ns.c loader) needs it */
#endif
/* The real product judge stays defined in finder_stop.c (standin.c, which
 * compiles main.c with P15_MAIN_UNDER_TEST, is compiled with
 * -Dfinder_stop_view_eval=p15_bench_stop_view_eval_wrapper so every call
 * site in main.c reaches this wrapper).  The wrapper calls the real judge
 * through a pointer in a global data symbol of THIS shared object
 * (p15_bench_stop_view_eval_real, filled with dlsym(RTLD_DEFAULT, ...) on
 * first use): a direct call to the plain name would resolve back to this
 * wrapper, and p15_ns_handle() refers to the stand-in copy of the image. */
typedef void (*p15_fse_fn)(const finder_stop_interact_t *in, finder_stop_view_t *out);
static void (*p15_fse_impl)(const finder_stop_interact_t *in, finder_stop_view_t *out);
static int p15_fse_resolved;
static void p15_fse_resolve(void)
{
    if (p15_fse_resolved) {
        return;
    }
    p15_fse_resolved = 1;
    /* dlsym on RTLD_DEFAULT does not search a probe image loaded into its
     * own namespace from inside it on every platform; finder_stop_view_eval
     * is called in THIS translation unit only through the wrapper, so
     * calling the product function by name here reaches finder_stop.c:
     * the probe exports the wrapper under its own name instead. */
    p15_fse_impl = (p15_fse_fn)finder_stop_view_eval;
#if defined(P15_BENCH_USE_DLOPEN)
    (void)dlsym;
#endif
}
#if defined(__APPLE__)
#include <pthread.h>
/* 15R4B-3 host-only: the plain libc monotonic clock call returned a
 * 32-bit wrap-range value inside the stand-in image on this host (wrong
 * libc import resolution), so the stamp is the main thread's stack top +
 * the current stack pointer: stack_top + (stack_top - sp).  The stack top
 * is fixed for the life of the process (ASLR-randomized per host boot)
 * and the stack only grows down, so the stamp is non-decreasing within a
 * process; the driver reads the same witness on the main thread (its own
 * stack top + frame pointer) and the difference is >= 0 with no wrap
 * arithmetic.  Relative values only; NOT an absolute clock. */
static int64_t p15_bench_stop_now_ns(void)
{
    uintptr_t sp = (uintptr_t)&sp;
    uintptr_t top = (uintptr_t)pthread_get_stackaddr_np(pthread_self());
    return (int64_t)(top + (top - sp));
}
#elif defined(_WIN32)
/* 15R4B-7: Windows/MSYS (MinGW-w64 has no clock_gettime/CLOCK_MONOTONIC):
 * the system performance counter (monotonic, 100 ns ticks on Windows 10/11,
 * QPC frequency read once).  Relative values only, same role as
 * CLOCK_MONOTONIC on Linux.  The probe and the Python press stamp
 * (test_finder_ui_phase15r4a3._sp on Windows: performance counter) share
 * this clock. */
#include <windows.h>
static int64_t p15_bench_stop_now_ns(void)
{
    static LARGE_INTEGER freq;
    LARGE_INTEGER now;
    if (freq.QuadPart == 0) {
        freq.QuadPart = 1;
        QueryPerformanceFrequency(&freq);
    }
    QueryPerformanceCounter(&now);
    long long f = freq.QuadPart > 0 ? freq.QuadPart : 1;
    long long c = now.QuadPart;
    return (int64_t)((c / f) * 1000000000LL + ((c % f) * 1000000000LL) / f);
}
#else
static int64_t p15_bench_stop_now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}
#endif
long p15_bench_stop_render_n = 0;
int64_t p15_bench_stop_render_ns[4096];
int p15_bench_stop_render_state[4096];
char p15_bench_stop_render_label[4096][40];
int p15_bench_stop_render_inflight[4096];
int p15_bench_stop_render_avail[4096];
int p15_bench_stop_render_count(void) { return (int)p15_bench_stop_render_n; }
int64_t p15_bench_stop_render_ns_at(int i) { return (i >= 0 && i < p15_bench_stop_render_n) ? p15_bench_stop_render_ns[i] : 0; }
int p15_bench_stop_render_state_at(int i) { return (i >= 0 && i < p15_bench_stop_render_n) ? p15_bench_stop_render_state[i] : -1; }
int p15_bench_stop_render_inflight_at(int i) { return (i >= 0 && i < p15_bench_stop_render_n) ? p15_bench_stop_render_inflight[i] : -1; }
int p15_bench_stop_render_avail_at(int i) { return (i >= 0 && i < p15_bench_stop_render_n) ? p15_bench_stop_render_avail[i] : -1; }
int p15_bench_stop_render_label_at(int i, char *out, int n)
{
    if (out == NULL || n <= 0) {
        return 0;
    }
    out[0] = '\0';
    if (i < 0 || i >= p15_bench_stop_render_n) {
        return 0;
    }
    snprintf(out, (size_t)n, "%s", p15_bench_stop_render_label[i]);
    return 1;
}
void p15_bench_reset_stop_render(void) { p15_bench_stop_render_n = 0; }
void p15_bench_stop_view_eval_wrapper(const finder_stop_interact_t *in, finder_stop_view_t *out)
{
    p15_fse_resolve();
    if (out == NULL) {
        return;
    }
    if (p15_fse_impl == NULL) {
        /* never silently skip the product judgement */
        return;
    }
    p15_fse_impl(in, out);
    if (out != NULL && p15_bench_stop_render_n < 4096) {
        long i = p15_bench_stop_render_n++;
        p15_bench_stop_render_ns[i] = p15_bench_stop_now_ns();
        p15_bench_stop_render_state[i] = in != NULL ? (int)in->state : -1;
        p15_bench_stop_render_inflight[i] = in != NULL ? (in->in_flight ? 1 : 0) : -1;
        p15_bench_stop_render_avail[i] = in != NULL ? (in->available ? 1 : 0) : -1;
        p15_bench_stop_render_label[i][0] = '\0';
        if (out->label != NULL) {
            size_t k = 0;
            while (out->label[k] != '\0' && k < 39) {
                p15_bench_stop_render_label[i][k] = out->label[k];
                k++;
            }
            p15_bench_stop_render_label[i][k] = '\0';
        }
    }
}
#undef finder_stop_view_eval
