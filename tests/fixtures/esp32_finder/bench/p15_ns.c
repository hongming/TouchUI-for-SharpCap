/* 15R4A-4 namespace shim: dlopen the unique bench library under a fresh
 * link-map name space and forward the bench_api entry points to it. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include "bench_api.h"
#include <stdint.h>
static void *g_h;
static void *sym(const char *n) { return g_h ? dlsym(g_h, n) : NULL; }
__attribute__((constructor)) static void p15_ns_init(void)
{
    const char *p = LIBPATH;
#ifdef __linux__
    /* Linux: each boot load of this shim (a private copy per boot, see
     * bench.py) maps the unique bench library under a fresh anonymous
     * link-map namespace, so two boots in one process never share the
     * firmware's static state (the dyld behaviour on macOS). */
    g_h = dlmopen(LM_ID_NEWLM, p, RTLD_NOW | RTLD_LOCAL);
#else
    g_h = dlopen(p, RTLD_NOW | RTLD_LOCAL);
#endif
    if (!g_h) { fprintf(stderr, "p15_ns: dlopen %s: %s\n", p, dlerror()); abort(); }
}
__attribute__((destructor)) static void p15_ns_fini(void) { if (g_h) dlclose(g_h); }
void *p15_ns_handle(void) { return g_h; }
void *p15_ns_dlsym(const char *n) { return sym(n); }
int p15_ns_selftest(void)
{
    int (*f)(void) = (int (*)(void))sym("p15_ns_selftest_impl");
    return f ? f() : -777;
}
int64_t p15_now_us(void) { int64_t (*f)(void) = (int64_t (*)(void))sym("p15_now_us"); return f(); }
void p15_advance_us(int64_t a0) { void (*f)(int64_t a0) = (void (*)(int64_t a0))sym("p15_advance_us"); return f(a0); }
void p15_set_now_us(int64_t a0) { void (*f)(int64_t a0) = (void (*)(int64_t a0))sym("p15_set_now_us"); return f(a0); }
void p15_lvgl_init(void) { void (*f)(void) = (void (*)(void))sym("p15_lvgl_init"); return f(); }
int p15_run_timers(void) { int (*f)(void) = (int (*)(void))sym("p15_run_timers"); return f(); }
void p15_timer_set_paused(int a0, int a1) { void (*f)(int a0, int a1) = (void (*)(int a0, int a1))sym("p15_timer_set_paused"); return f(a0, a1); }
int p15_timer_count(void) { int (*f)(void) = (int (*)(void))sym("p15_timer_count"); return f(); }
void p15_set_touch(int a0, const int * a1, const int * a2) { void (*f)(int a0, const int * a1, const int * a2) = (void (*)(int a0, const int * a1, const int * a2))sym("p15_set_touch"); return f(a0, a1, a2); }
void p15_note_brightness(int a0) { void (*f)(int a0) = (void (*)(int a0))sym("p15_note_brightness"); return f(a0); }
int p15_queue_depth(void) { int (*f)(void) = (int (*)(void))sym("p15_queue_depth"); return f(); }
int p15_queue_pop(p15_ui_cmd_t * a0) { int (*f)(p15_ui_cmd_t * a0) = (int (*)(p15_ui_cmd_t * a0))sym("p15_queue_pop"); return f(a0); }
void p15_harness_mark_tasks_ready(void) { void (*f)(void) = (void (*)(void))sym("p15_harness_mark_tasks_ready"); return f(); }
void p15_dispatch_ui_cmd(p15_ui_cmd_t * a0) { void (*f)(p15_ui_cmd_t * a0) = (void (*)(p15_ui_cmd_t * a0))sym("p15_dispatch_ui_cmd"); return f(a0); }
void p15_set_ui_pending(int a0) { void (*f)(int a0) = (void (*)(int a0))sym("p15_set_ui_pending"); return f(a0); }
void p15_set_boot_init_done(int a0) { void (*f)(int a0) = (void (*)(int a0))sym("p15_set_boot_init_done"); return f(a0); }
void p15_set_sim_stop(int a0, int a1, int a2, uint32_t a3, int a4) { void (*f)(int a0, int a1, int a2, uint32_t a3, int a4) = (void (*)(int a0, int a1, int a2, uint32_t a3, int a4))sym("p15_set_sim_stop"); return f(a0, a1, a2, a3, a4); }
void p15_set_link(int a0, int a1) { void (*f)(int a0, int a1) = (void (*)(int a0, int a1))sym("p15_set_link"); return f(a0, a1); }
int p15_usb_link_stop_press_calls(void) { int (*f)(void) = (int (*)(void))sym("p15_usb_link_stop_press_calls"); return f(); }
int p15_usb_link_stop_ui_observed_calls(void) { int (*f)(void) = (int (*)(void))sym("p15_usb_link_stop_ui_observed_calls"); return f(); }
int p15_usb_link_request_count(void) { int (*f)(void) = (int (*)(void))sym("p15_usb_link_request_count"); return f(); }
const char * p15_usb_link_last_path(void) { const char * (*f)(void) = (const char * (*)(void))sym("p15_usb_link_last_path"); return f(); }
const char * p15_usb_link_last_body(void) { const char * (*f)(void) = (const char * (*)(void))sym("p15_usb_link_last_body"); return f(); }
void p15_usb_resp_reset(void) { void (*f)(void) = (void (*)(void))sym("p15_usb_resp_reset"); return f(); }
void p15_usb_set_default(int a0, const char * a1) { void (*f)(int a0, const char * a1) = (void (*)(int a0, const char * a1))sym("p15_usb_set_default"); return f(a0, a1); }
void p15_usb_push_response(int a0, const char * a1) { void (*f)(int a0, const char * a1) = (void (*)(int a0, const char * a1))sym("p15_usb_push_response"); return f(a0, a1); }
void p15_usb_set_body_cap(int a0) { void (*f)(int a0) = (void (*)(int a0))sym("p15_usb_set_body_cap"); return f(a0); }
void p15_usb_clear_log(void) { void (*f)(void) = (void (*)(void))sym("p15_usb_clear_log"); return f(); }
int p15_usb_log_count(void) { int (*f)(void) = (int (*)(void))sym("p15_usb_log_count"); return f(); }
const char * p15_usb_log_get(int a0) { const char * (*f)(int a0) = (const char * (*)(int a0))sym("p15_usb_log_get"); return f(a0); }
int p15_usb_pending_status(void) { int (*f)(void) = (int (*)(void))sym("p15_usb_pending_status"); return f(); }
void p15_usb_link_reset(void) { void (*f)(void) = (void (*)(void))sym("p15_usb_link_reset"); return f(); }
void p15_state_set_image(int a0, int a1, int a2, int a3) { void (*f)(int a0, int a1, int a2, int a3) = (void (*)(int a0, int a1, int a2, int a3))sym("p15_state_set_image"); return f(a0, a1, a2, a3); }
void p15_state_set_rot(int a0, int a1, int a2) { void (*f)(int a0, int a1, int a2) = (void (*)(int a0, int a1, int a2))sym("p15_state_set_rot"); return f(a0, a1, a2); }
void p15_state_set_zoom(float a0, float a1, float a2) { void (*f)(float a0, float a1, float a2) = (void (*)(float a0, float a1, float a2))sym("p15_state_set_zoom"); return f(a0, a1, a2); }
void p15_state_set_optics(const char * a0, float a1, float a2, int a3, int a4) { void (*f)(const char * a0, float a1, float a2, int a3, int a4) = (void (*)(const char * a0, float a1, float a2, int a3, int a4))sym("p15_state_set_optics"); return f(a0, a1, a2, a3, a4); }
void p15_state_set_calibrating_geometry(int a0, int a1, int a2) { void (*f)(int a0, int a1, int a2) = (void (*)(int a0, int a1, int a2))sym("p15_state_set_calibrating_geometry"); return f(a0, a1, a2); }
void p15_state_set_message(const char * a0) { void (*f)(const char * a0) = (void (*)(const char * a0))sym("p15_state_set_message"); return f(a0); }
void p15_state_set_overlay(int a0, int a1, int a2) { void (*f)(int a0, int a1, int a2) = (void (*)(int a0, int a1, int a2))sym("p15_state_set_overlay"); return f(a0, a1, a2); }
void p15_state_set_target(int a0, const char * a1, const char * a2, const char * a3, float a4, float a5, float a6, int a7, int a8) { void (*f)(int a0, const char * a1, const char * a2, const char * a3, float a4, float a5, float a6, int a7, int a8) = (void (*)(int a0, const char * a1, const char * a2, const char * a3, float a4, float a5, float a6, int a7, int a8))sym("p15_state_set_target"); return f(a0, a1, a2, a3, a4, a5, a6, a7, a8); }
void p15_state_set_validity(int a0, int a1, const char * a2) { void (*f)(int a0, int a1, const char * a2) = (void (*)(int a0, int a1, const char * a2))sym("p15_state_set_validity"); return f(a0, a1, a2); }
void p15_state_set_solve_text(const char * a0) { void (*f)(const char * a0) = (void (*)(const char * a0))sym("p15_state_set_solve_text"); return f(a0); }
void p15_state_set_lock(const char * a0, const char * a1, const char * a2, int a3) { void (*f)(const char * a0, const char * a1, const char * a2, int a3) = (void (*)(const char * a0, const char * a1, const char * a2, int a3))sym("p15_state_set_lock"); return f(a0, a1, a2, a3); }
void p15_state_set_lens(const char * a0, float a1, float a2, float a3, float a4) { void (*f)(const char * a0, float a1, float a2, float a3, float a4) = (void (*)(const char * a0, float a1, float a2, float a3, float a4))sym("p15_state_set_lens"); return f(a0, a1, a2, a3, a4); }
void p15_state_set_angular(float a0, float a1, int a2) { void (*f)(float a0, float a1, int a2) = (void (*)(float a0, float a1, int a2))sym("p15_state_set_angular"); return f(a0, a1, a2); }
void p15_state_dump(char * a0, int a1) { void (*f)(char * a0, int a1) = (void (*)(char * a0, int a1))sym("p15_state_dump"); return f(a0, a1); }
void p15_state_reset_like_boot(void) { void (*f)(void) = (void (*)(void))sym("p15_state_reset_like_boot"); return f(); }
void p15_ui_state_dump(char * a0, int a1) { void (*f)(char * a0, int a1) = (void (*)(char * a0, int a1))sym("p15_ui_state_dump"); return f(a0, a1); }
void app_main(void) { void (*f)(void) = (void (*)(void))sym("app_main"); return f(); }
void p15_build_ui_only(void) { void (*f)(void) = (void (*)(void))sym("p15_build_ui_only"); return f(); }
void p15_stop_layout_apply_now(void) { void (*f)(void) = (void (*)(void))sym("p15_stop_layout_apply_now"); return f(); }
void p15_toggle_immersive(void) { void (*f)(void) = (void (*)(void))sym("p15_toggle_immersive"); return f(); }
void p15_single_tap(int a0, int a1) { void (*f)(int a0, int a1) = (void (*)(int a0, int a1))sym("p15_single_tap"); return f(a0, a1); }
void p15_tick(void) { void (*f)(void) = (void (*)(void))sym("p15_tick"); return f(); }
int p15_preview_point_allowed(int a0, int a1) { int (*f)(int a0, int a1) = (int (*)(int a0, int a1))sym("p15_preview_point_allowed"); return f(a0, a1); }
int p15_build_view(float * a0) { int (*f)(float * a0) = (int (*)(float * a0))sym("p15_build_view"); return f(a0); }
int p15_calibration_enter(void) { int (*f)(void) = (int (*)(void))sym("p15_calibration_enter"); return f(); }
int p15_calibration_pick(int a0, int a1) { int (*f)(int a0, int a1) = (int (*)(int a0, int a1))sym("p15_calibration_pick"); return f(a0, a1); }
int p15_calibration_save(void) { int (*f)(void) = (int (*)(void))sym("p15_calibration_save"); return f(); }
void p15_calibration_exit(int a0) { void (*f)(int a0) = (void (*)(int a0))sym("p15_calibration_exit"); return f(a0); }
int p15_calibrating(void) { int (*f)(void) = (int (*)(void))sym("p15_calibrating"); return f(); }
void p15_cal_status(float * a0) { void (*f)(float * a0) = (void (*)(float * a0))sym("p15_cal_status"); return f(a0); }
void p15_get_pan(float * a0, float * a1) { void (*f)(float * a0, float * a1) = (void (*)(float * a0, float * a1))sym("p15_get_pan"); return f(a0, a1); }
void p15_get_zoom(float * a0) { void (*f)(float * a0) = (void (*)(float * a0))sym("p15_get_zoom"); return f(a0); }
void p15_get_view_h(int * a0) { void (*f)(int * a0) = (void (*)(int * a0))sym("p15_get_view_h"); return f(a0); }
void p15_set_pan(float a0, float a1) { void (*f)(float a0, float a1) = (void (*)(float a0, float a1))sym("p15_set_pan"); return f(a0, a1); }
void p15_optics_handle_request(void) { void (*f)(void) = (void (*)(void))sym("p15_optics_handle_request"); return f(); }
int p15_optics_done_seq(void) { int (*f)(void) = (int (*)(void))sym("p15_optics_done_seq"); return f(); }
int p15_optics_done_ok(void) { int (*f)(void) = (int (*)(void))sym("p15_optics_done_ok"); return f(); }
void p15_set_view_rot(int a0) { void (*f)(int a0) = (void (*)(int a0))sym("p15_set_view_rot"); return f(a0); }
void p15_set_view_flip(int a0, int a1) { void (*f)(int a0, int a1) = (void (*)(int a0, int a1))sym("p15_set_view_flip"); return f(a0, a1); }
void p15_set_reticle_mode(int a0) { void (*f)(int a0) = (void (*)(int a0))sym("p15_set_reticle_mode"); return f(a0); }
void p15_set_overlay_enabled(int a0) { void (*f)(int a0) = (void (*)(int a0))sym("p15_set_overlay_enabled"); return f(a0); }
void p15_apply_zoom(float a0) { void (*f)(float a0) = (void (*)(float a0))sym("p15_apply_zoom"); return f(a0); }
void p15_reset_view(void) { void (*f)(void) = (void (*)(void))sym("p15_reset_view"); return f(); }
void p15_close_all_modals(void) { void (*f)(void) = (void (*)(void))sym("p15_close_all_modals"); return f(); }
int p15_modal_any_open(void) { int (*f)(void) = (int (*)(void))sym("p15_modal_any_open"); return f(); }
void p15_open_settings(void) { void (*f)(void) = (void (*)(void))sym("p15_open_settings"); return f(); }
void p15_sync_start_open(void) { void (*f)(void) = (void (*)(void))sym("p15_sync_start_open"); return f(); }
int p15_sync_modal_visible(void) { int (*f)(void) = (int (*)(void))sym("p15_sync_modal_visible"); return f(); }
int p15_sync_confirm_tap(int a0, int a1) { int (*f)(int a0, int a1) = (int (*)(int a0, int a1))sym("p15_sync_confirm_tap"); return f(a0, a1); }
void p15_sync_ui_refresh_pub(void) { void (*f)(void) = (void (*)(void))sym("p15_sync_ui_refresh_pub"); return f(); }
void p15_stop_ui_refresh_pub(void) { void (*f)(void) = (void (*)(void))sym("p15_stop_ui_refresh_pub"); return f(); }
int p15_stop_view_label(char * a0, int a1) { int (*f)(char * a0, int a1) = (int (*)(char * a0, int a1))sym("p15_stop_view_label"); return f(a0, a1); }
int p15_stop_view_drawn(void) { int (*f)(void) = (int (*)(void))sym("p15_stop_view_drawn"); return f(); }
int p15_sync_entry_tap(int a0, int a1) { int (*f)(int a0, int a1) = (int (*)(int a0, int a1))sym("p15_sync_entry_tap"); return f(a0, a1); }
void p15_fire_event(int a0, int a1) { void (*f)(int a0, int a1) = (void (*)(int a0, int a1))sym("p15_fire_event"); return f(a0, a1); }
int p15_set_view_modal_open(int a0) { int (*f)(int a0) = (int (*)(int a0))sym("p15_set_view_modal_open"); return f(a0); }
void p15_set_alignment_page(int a0) { void (*f)(int a0) = (void (*)(int a0))sym("p15_set_alignment_page"); return f(a0); }
void p15_set_sys_page(int a0) { void (*f)(int a0) = (void (*)(int a0))sym("p15_set_sys_page"); return f(a0); }
void p15_set_overlay_page(int a0) { void (*f)(int a0) = (void (*)(int a0))sym("p15_set_overlay_page"); return f(a0); }
void p15_set_param_page(int a0) { void (*f)(int a0) = (void (*)(int a0))sym("p15_set_param_page"); return f(a0); }
int p15_obj_count(void) { int (*f)(void) = (int (*)(void))sym("p15_obj_count"); return f(); }
int p15_obj_get(int a0, p15_obj_info_t * a1) { int (*f)(int a0, p15_obj_info_t * a1) = (int (*)(int a0, p15_obj_info_t * a1))sym("p15_obj_get"); return f(a0, a1); }
int p15_obj_index_of(int a0) { int (*f)(int a0) = (int (*)(int a0))sym("p15_obj_index_of"); return f(a0); }
int p15_find_by_role(const char * a0) { int (*f)(const char * a0) = (int (*)(const char * a0))sym("p15_find_by_role"); return f(a0); }
int p15_role_count(void) { int (*f)(void) = (int (*)(void))sym("p15_role_count"); return f(); }
int p15_role_get(int a0, p15_named_t * a1) { int (*f)(int a0, p15_named_t * a1) = (int (*)(int a0, p15_named_t * a1))sym("p15_role_get"); return f(a0, a1); }
int p15_hit_test(int a0, int a1) { int (*f)(int a0, int a1) = (int (*)(int a0, int a1))sym("p15_hit_test"); return f(a0, a1); }
int p15_obj_fire_event(int a0, int a1) { int (*f)(int a0, int a1) = (int (*)(int a0, int a1))sym("p15_obj_fire_event"); return f(a0, a1); }
void p15_q_add(const char * a0, int a1, const char * a2) { void (*f)(const char * a0, int a1, const char * a2) = (void (*)(const char * a0, int a1, const char * a2))sym("p15_q_add"); return f(a0, a1, a2); }
int p15_q_take(const char * a0, const char * a1, char * a2, size_t a3, int * a4) { int (*f)(const char * a0, const char * a1, char * a2, size_t a3, int * a4) = (int (*)(const char * a0, const char * a1, char * a2, size_t a3, int * a4))sym("p15_q_take"); return f(a0, a1, a2, a3, a4); }
void p15_set_screen(int a0, int a1) { void (*f)(int a0, int a1) = (void (*)(int a0, int a1))sym("p15_set_screen"); return f(a0, a1); }
int p15_optics_save_http_status(int a0, const char * a1) { int (*f)(int a0, const char * a1) = (int (*)(int a0, const char * a1))sym("p15_optics_save_http_status"); return f(a0, a1); }
int p15_obj_id(const lv_obj_t * a0) { int (*f)(const lv_obj_t * a0) = (int (*)(const lv_obj_t * a0))sym("p15_obj_id"); return f(a0); }
void p15_hitcheck_install(int a0) { void (*f)(int a0) = (void (*)(int a0))sym("p15_hitcheck_install"); return f(a0); }
void p15_hitcheck_reset(void) { void (*f)(void) = (void (*)(void))sym("p15_hitcheck_reset"); return f(); }
int p15_hitcheck_status(int * a0, int * a1, char * a2) { int (*f)(int * a0, int * a1, char * a2) = (int (*)(int * a0, int * a1, char * a2))sym("p15_hitcheck_status"); return f(a0, a1, a2); }

/* 15R4B-3 host-only: thin wrappers for the C STOP status render probe
 * (bench_glue.c: one record per real stop_ui_refresh() -> finder_stop_view_eval()
 * call: host monotonic_ns, evaluated state / availability / in-flight, and the
 * label text handed to lv_label_set_text()).  Fixture only, never product. */
void p15_bench_reset_stop_render(void) { void (*f)(void) = (void (*)(void))sym("p15_bench_reset_stop_render"); if (f) f(); }
int p15_bench_stop_render_count(void) { int (*f)(void) = (int (*)(void))sym("p15_bench_stop_render_count"); return f ? f() : -1; }
int64_t p15_bench_stop_render_ns_at(int a0) { int64_t (*f)(int) = (int64_t (*)(int))sym("p15_bench_stop_render_ns_at"); return f ? f(a0) : 0; }
int p15_bench_stop_render_state_at(int a0) { int (*f)(int) = (int (*)(int))sym("p15_bench_stop_render_state_at"); return f ? f(a0) : -1; }
int p15_bench_stop_render_inflight_at(int a0) { int (*f)(int) = (int (*)(int))sym("p15_bench_stop_render_inflight_at"); return f ? f(a0) : -1; }
int p15_bench_stop_render_avail_at(int a0) { int (*f)(int) = (int (*)(int))sym("p15_bench_stop_render_avail_at"); return f ? f(a0) : -1; }
int p15_bench_stop_render_label_at(int a0, char * a1, int a2) { int (*f)(int, char *, int) = (int (*)(int, char *, int))sym("p15_bench_stop_render_label_at"); return f ? f(a0, a1, a2) : 0; }
