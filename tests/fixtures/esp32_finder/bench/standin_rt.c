/* host runtime half of standin.c (no firmware include) */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdbool.h>
#include <math.h>
#include "standin.h"
/* ====================== stand-in runtime + script ========================= */

#include "bench_api.h"
#include <setjmp.h>
jmp_buf p15_app_main_jmp;
int p15_app_main_jmp_armed = 0;

/* ---- shim headers declared by the compile flags' include path ---- */
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"
#include "freertos/queue.h"
#include "esp_log.h"
#include "esp_err.h"
#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "lvgl.h"
#include "bsp/esp-bsp.h"
#include "usb_link.h"
#include "finder_config.h"
#include "finder_sync_ui.h"
#include "esp_system.h"
#include "esp_random.h"
#include "tinyusb.h"
#include "tinyusb_cdc_acm.h"
#include "tinyusb_default_config.h"
#include "esp_jpeg_dec.h"
#include "app_log.h"

/* ---- virtual clocks ---- */
static int64_t g_now_us = 1000000;
int64_t p15_now_us(void) { return g_now_us; }
void p15_advance_us(int64_t us) { if (us > 0) g_now_us += us; }
int64_t esp_timer_get_time(void) { return g_now_us; }
uint32_t lv_tick_get(void) { return (uint32_t)(g_now_us / 1000); }
void lv_tick_inc(uint32_t ms) { (void)ms; }
void lv_tick_set_cb(lv_tick_get_cb_t cb) { (void)cb; }
uint32_t esp_log_timestamp(void) { return (uint32_t)(g_now_us / 1000); }
TickType_t xTaskGetTickCount(void) { return (TickType_t)(g_now_us / 1000); }

/* ---- FreeRTOS no-op shims (tasks are not started in this harness) ---- */
typedef struct { int taken; int binary; int given; } p15_sem_t;
typedef struct { uint8_t *buf; int len, item, head, tail, count; } p15_queue_t;
static p15_sem_t g_sem_pool[8];
static int g_sem_n = 0;
SemaphoreHandle_t xSemaphoreCreateBinaryStatic(StaticSemaphore_t *s)
{
    (void)s;
    p15_sem_t *m = &g_sem_pool[g_sem_n++ & 7];
    memset(m, 0, sizeof(*m));
    m->binary = 1;
    return m;
}
SemaphoreHandle_t xSemaphoreCreateMutexStatic(StaticSemaphore_t *s)
{
    (void)s;
    p15_sem_t *m = &g_sem_pool[g_sem_n++ & 7];
    memset(m, 0, sizeof(*m));
    return m;
}
TickType_t xSemaphoreTake(SemaphoreHandle_t s, TickType_t wait)
{
    (void)wait;
    p15_sem_t *m = (p15_sem_t *)s;
    if (m == NULL) return pdTRUE;
    if (m->binary) { if (m->given) { m->given = 0; return pdTRUE; } return pdFALSE; }
    m->taken++;
    return pdTRUE;
}
BaseType_t xSemaphoreGive(SemaphoreHandle_t s)
{
    p15_sem_t *m = (p15_sem_t *)s;
    if (m == NULL) return pdTRUE;
    if (m->binary) { m->given = 1; return pdTRUE; }
    if (m->taken > 0) m->taken--;
    return pdTRUE;
}
static p15_queue_t g_queues[4];
static int g_queue_n = 0;
QueueHandle_t xQueueCreateStatic(UBaseType_t len, UBaseType_t item, uint8_t *storage, StaticQueue_t *q)
{
    (void)q;
    p15_queue_t *h = &g_queues[g_queue_n++ & 3];
    memset(h, 0, sizeof(*h));
    h->buf = storage; h->len = (int)len; h->item = (int)item;
    return h;
}
BaseType_t xQueueSend(QueueHandle_t q, const void *item, TickType_t wait)
{
    (void)wait;
    p15_queue_t *h = (p15_queue_t *)q;
    if (h == NULL || h->count >= h->len) return pdFALSE;
    memcpy(h->buf + (size_t)h->tail * (size_t)h->item, item, (size_t)h->item);
    h->tail = (h->tail + 1) % h->len; h->count++;
    return pdTRUE;
}
BaseType_t xQueueReceive(QueueHandle_t q, void *item, TickType_t wait)
{
    (void)wait;
    p15_queue_t *h = (p15_queue_t *)q;
    if (h == NULL || h->count <= 0) return pdFALSE;
    memcpy(item, h->buf + (size_t)h->head * (size_t)h->item, (size_t)h->item);
    h->head = (h->head + 1) % h->len; h->count--;
    return pdTRUE;
}
UBaseType_t uxQueueMessagesWaiting(QueueHandle_t q)
{
    p15_queue_t *h = (p15_queue_t *)q;
    return h ? (UBaseType_t)h->count : 0;
}
TaskHandle_t xTaskCreateStatic(TaskFunction_t fn, const char *name, uint32_t stack, void *arg, unsigned prio, StackType_t *sb, StaticTask_t *t)
{
    (void)fn; (void)name; (void)stack; (void)arg; (void)prio; (void)sb; (void)t; return NULL;
}
BaseType_t xTaskCreatePinnedToCore(TaskFunction_t fn, const char *name, uint32_t stack, void *arg, unsigned prio, TaskHandle_t *out, int core)
{
    (void)fn; (void)name; (void)stack; (void)arg; (void)prio; (void)core; if (out) *out = NULL; return pdPASS;
}
BaseType_t xTaskCreate(TaskFunction_t fn, const char *name, uint32_t stack, void *arg, unsigned prio, TaskHandle_t *out)
{
    (void)fn; (void)name; (void)stack; (void)arg; (void)prio; if (out) *out = NULL; return pdPASS;
}
#include <setjmp.h>
#include <unistd.h>
extern jmp_buf p15_app_main_jmp;
extern int p15_app_main_jmp_armed;
void vTaskDelay(TickType_t t)
{
    /* app_main's supervisor loop waits 1000 ms; the other waits (50 ms boot
     * screen, 5 ms readiness) just return.  For the glue TU, which includes
     * main.c, vTaskDelay is renamed to p15_fw_vTaskDelay and forwards here. */
    if ((uint32_t)t >= 1000u && p15_app_main_jmp_armed) {
        p15_app_main_jmp_armed = 0;
        longjmp(p15_app_main_jmp, 1);
    }
}
void vTaskDelete(TaskHandle_t h) { (void)h; }
const char *pcTaskGetName(TaskHandle_t h) { (void)h; return "host"; }
void esp_fill_random(void *b, size_t n) { memset(b, 0, n); }
uint32_t esp_random(void) { return 0x12345678u; }
void *heap_caps_calloc(size_t n, size_t s, uint32_t c) { (void)c; return calloc(n, s); }
void *heap_caps_malloc(size_t s, uint32_t c) { (void)c; return malloc(s); }
#if defined(_WIN32)
/* 15R4B-7: MinGW-w64 (UCRT) declares posix_memalign only with _POSIX_C_SOURCE;
 * _aligned_malloc/_aligned_free is its aligned allocation. */
#include <malloc.h>
void *heap_caps_aligned_alloc(size_t a, size_t s, uint32_t c) { (void)c; size_t al = a < sizeof(void *) ? sizeof(void *) : a; if ((al & (al - 1)) != 0) al = 16; return _aligned_malloc(s ? s : 1, al); }
#define p15_aligned_free(p) _aligned_free(p)
#else
void *heap_caps_aligned_alloc(size_t a, size_t s, uint32_t c) { (void)c; void *p = NULL; if (posix_memalign(&p, a < sizeof(void *) ? sizeof(void *) : a, s ? s : 1) != 0) return NULL; return p; }
#define p15_aligned_free(p) free(p)
#endif
void *heap_caps_realloc(void *p, size_t s, uint32_t c) { (void)c; return realloc(p, s); }
void heap_caps_free(void *p) { if (p) p15_aligned_free(p); }
size_t heap_caps_get_free_size(uint32_t c) { (void)c; return 4u << 20; }
size_t heap_caps_get_largest_free_block(uint32_t c) { (void)c; return 2u << 20; }
esp_err_t tinyusb_driver_install(const tinyusb_config_t *c) { (void)c; return ESP_OK; }
esp_err_t tinyusb_cdcacm_init(const tinyusb_config_cdcacm_t *c) { (void)c; return ESP_OK; }
esp_err_t tinyusb_cdcacm_read(int itf, uint8_t *buf, size_t len, size_t *out) { (void)itf; (void)buf; (void)len; if (out) *out = 0; return ESP_OK; }
size_t tinyusb_cdcacm_write_queue(int itf, const uint8_t *d, size_t n) { (void)itf; (void)d; return n; }
esp_err_t tinyusb_cdcacm_write_flush(int itf, unsigned t) { (void)itf; (void)t; return ESP_OK; }
jpeg_error_t jpeg_dec_open(jpeg_dec_config_t *c, jpeg_dec_handle_t *h) { (void)c; if (h) *h = NULL; return -1; }
jpeg_error_t jpeg_dec_parse_header(jpeg_dec_handle_t h, jpeg_dec_io_t *io, jpeg_dec_header_info_t *i) { (void)h; (void)io; (void)i; return -1; }
jpeg_error_t jpeg_dec_get_outbuf_len(jpeg_dec_handle_t h, int *l) { (void)h; if (l) *l = 0; return -1; }
jpeg_error_t jpeg_dec_process(jpeg_dec_handle_t h, jpeg_dec_io_t *io) { (void)h; (void)io; return -1; }
jpeg_error_t jpeg_dec_close(jpeg_dec_handle_t h) { (void)h; return 0; }

/* ---- BSP shim ---- */
int bsp_display_brightness_set(int pct) { p15_note_brightness(pct); return 0; }
void *bsp_display_start(void) { return (void *)1; }
struct _lv_indev_t { int d; };
struct _lv_indev_t g_p15_indev;
lv_indev_t *bsp_display_get_input_dev(void) { return &g_p15_indev; }
void lv_indev_set_long_press_time(lv_indev_t *i, uint16_t t) { (void)i; (void)t; }
void lv_indev_get_point(const lv_indev_t *i, lv_point_t *p) { (void)i; p->x = 0; p->y = 0; }
lv_indev_t *lv_indev_active(void) { return &g_p15_indev; }
static bsp_touch_diag_t g_touch_diag;
void bsp_touch_diag_snapshot(bsp_touch_diag_t *o) { *o = g_touch_diag; }
void p15_touch_diag_count(uint32_t samples, uint32_t read_errors, uint32_t press_edges, uint32_t release_edges, uint32_t max_points)
{
    g_touch_diag.samples = samples;
    g_touch_diag.read_errors = read_errors;
    g_touch_diag.press_edges = press_edges;
    g_touch_diag.release_edges = release_edges;
    g_touch_diag.max_points = max_points;
}
static int g_touch_n = 0, g_touch_x[8], g_touch_y[8];
void p15_set_touch(int n, const int *xs, const int *ys)
{
    g_touch_n = n < 0 ? 0 : (n > 8 ? 8 : n);
    for (int i = 0; i < g_touch_n; i++) { g_touch_x[i] = xs[i]; g_touch_y[i] = ys[i]; }
}
int bsp_touch_raw_count(void) { return g_touch_n; }
bool bsp_touch_raw_point(int idx, int *x, int *y)
{
    if (idx < 0 || idx >= g_touch_n) return false;
    *x = g_touch_x[idx]; *y = g_touch_y[idx]; return true;
}

/* ---- LVGL stand-in object tree ---- */
#define P15_MAX_OBJS 4096
#define P15_MAX_CHILD 256
#define P15_MAX_EVENTS 16
struct _lv_obj_t {
    int used;
    int id;
    int kind; /* 0 screen, 1 layer_top, 2 obj, 3 button, 4 label, 5 image, 6 slider */
    lv_obj_t *parent;
    lv_obj_t *child[P15_MAX_CHILD];
    int nchild;
    int x, y, w, h;
    int has_pos, has_size;
    uint32_t flags;
    uint32_t state;
    uint8_t bg_opa;
    uint8_t opa;
    uint8_t bg_image_opa;
    uint32_t bg_color;
    int has_bg_color;
    int radius;
    int border_w;
    int pad_all;
    const lv_font_t *font;
    char text[256];
    int long_mode;
    int32_t slider_value, slider_min, slider_max;
    const void *img_src;
    uint32_t img_scale;
    void *user_data;
    struct { lv_event_cb_t cb; int32_t filter; void *ud; } ev[P15_MAX_EVENTS];
    int nev;
    int ext_draw;
    int ext_click;
};
static struct _lv_obj_t g_objs[P15_MAX_OBJS];
static int g_obj_next_id = 1;
static struct _lv_obj_t g_screen_obj, g_layer_top_obj, g_layer_sys_obj;
static lv_timer_t *g_timers[32];
static int g_ntimers = 0;
struct _lv_timer_t { lv_timer_cb_t cb; uint32_t period; void *ud; int paused; uint32_t last_ms; };
static struct _lv_timer_t g_timer_objs[32];
static lv_font_t g_font_dummy;
const lv_font_t lv_font_montserrat_8 = {0}, lv_font_montserrat_10 = {0}, lv_font_montserrat_12 = {0}, lv_font_montserrat_14 = {0},
    lv_font_montserrat_16 = {0}, lv_font_montserrat_18 = {0}, lv_font_montserrat_20 = {0}, lv_font_montserrat_22 = {0},
    lv_font_montserrat_24 = {0}, lv_font_montserrat_28 = {0}, lv_font_montserrat_32 = {0}, lv_font_montserrat_36 = {0},
    lv_font_montserrat_40 = {0}, lv_font_montserrat_48 = {0};

static lv_obj_t *obj_new(lv_obj_t *parent, int kind)
{
    for (int i = 0; i < P15_MAX_OBJS; i++) {
        if (!g_objs[i].used) {
            lv_obj_t *o = &g_objs[i];
            memset(o, 0, sizeof(*o));
            o->used = 1; o->id = g_obj_next_id++; o->kind = kind;
            o->parent = parent;
            o->bg_opa = LV_OPA_TRANSP;
            o->opa = LV_OPA_COVER;
            o->bg_image_opa = LV_OPA_COVER;
            o->font = &lv_font_montserrat_14;
            o->slider_min = 0; o->slider_max = 100;
            o->img_scale = 256;
            if (kind == 3 || kind == 6) o->flags |= LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_SCROLLABLE;
            if (kind == 2) o->flags |= LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_SCROLLABLE;
            if (parent != NULL && parent->nchild < P15_MAX_CHILD) parent->child[parent->nchild++] = o;
            return o;
        }
    }
    return NULL;
}
static void init_root(lv_obj_t *o, int kind)
{
    memset(o, 0, sizeof(*o));
    o->used = 1; o->kind = kind; o->id = g_obj_next_id++;
    o->w = 720; o->h = 720; o->has_size = 1;
    o->bg_opa = LV_OPA_TRANSP; o->opa = LV_OPA_COVER; o->bg_image_opa = LV_OPA_COVER;
}
void p15_lvgl_init(void)
{
    memset(g_objs, 0, sizeof(g_objs));
    g_obj_next_id = 1; g_ntimers = 0;
    init_root(&g_screen_obj, 0);
    init_root(&g_layer_top_obj, 1);
    init_root(&g_layer_sys_obj, 1);
}
lv_obj_t *lv_screen_active(void) { return &g_screen_obj; }
lv_obj_t *lv_layer_top(void) { return &g_layer_top_obj; }
lv_obj_t *lv_layer_sys(void) { return &g_layer_sys_obj; }
lv_obj_t *lv_obj_create(lv_obj_t *p) { return obj_new(p, 2); }
lv_obj_t *lv_button_create(lv_obj_t *p) { return obj_new(p, 3); }
lv_obj_t *lv_label_create(lv_obj_t *p) { lv_obj_t *o = obj_new(p, 4); if (o) o->flags &= ~(uint32_t)LV_OBJ_FLAG_CLICKABLE; return o; }
lv_obj_t *lv_image_create(lv_obj_t *p) { return obj_new(p, 5); }
lv_obj_t *lv_slider_create(lv_obj_t *p) { return obj_new(p, 6); }
static void free_subtree(lv_obj_t *o)
{
    for (int i = 0; i < o->nchild; i++) free_subtree(o->child[i]);
    o->used = 0;
}
void lv_obj_delete(lv_obj_t *o)
{
    if (o == NULL || !o->used || o == &g_screen_obj || o == &g_layer_top_obj) return;
    if (o->parent) {
        for (int i = 0; i < o->parent->nchild; i++) {
            if (o->parent->child[i] == o) {
                for (int j = i; j + 1 < o->parent->nchild; j++) o->parent->child[j] = o->parent->child[j + 1];
                o->parent->nchild--;
                break;
            }
        }
    }
    free_subtree(o);
}
void lv_obj_clean(lv_obj_t *o) { if (o) { for (int i = 0; i < o->nchild; i++) free_subtree(o->child[i]); o->nchild = 0; } }
void lv_obj_set_pos(lv_obj_t *o, int32_t x, int32_t y) { if (o) { o->x = x; o->y = y; o->has_pos = 1; } }
void lv_obj_set_x(lv_obj_t *o, int32_t x) { if (o) { o->x = x; o->has_pos = 1; } }
void lv_obj_set_y(lv_obj_t *o, int32_t y) { if (o) { o->y = y; o->has_pos = 1; } }
void lv_obj_set_size(lv_obj_t *o, int32_t w, int32_t h) { if (o) { o->w = w; o->h = h; o->has_size = 1; } }
void lv_obj_set_width(lv_obj_t *o, int32_t w) { if (o) { o->w = w; o->has_size = 1; } }
void lv_obj_set_height(lv_obj_t *o, int32_t h) { if (o) { o->h = h; o->has_size = 1; } }
int32_t lv_obj_get_x(lv_obj_t *o) { return o ? o->x : 0; }
int32_t lv_obj_get_y(lv_obj_t *o) { return o ? o->y : 0; }
int32_t lv_obj_get_width(lv_obj_t *o) { return o ? o->w : 0; }
int32_t lv_obj_get_height(lv_obj_t *o) { return o ? o->h : 0; }
static void abs_origin(const lv_obj_t *o, int *ox, int *oy)
{
    int x = 0, y = 0;
    for (const lv_obj_t *p = o; p != NULL && p->parent != NULL; p = p->parent) { x += p->x; y += p->y; }
    *ox = x; *oy = y;
}
int32_t lv_obj_get_x2(lv_obj_t *o) { int ox, oy; if (!o) return 0; abs_origin(o, &ox, &oy); return ox + o->w; }
int32_t lv_obj_get_y2(lv_obj_t *o) { int ox, oy; if (!o) return 0; abs_origin(o, &ox, &oy); return oy + o->h; }
void lv_obj_get_coords(const lv_obj_t *o, lv_area_t *a)
{
    int ox = 0, oy = 0;
    if (o) abs_origin(o, &ox, &oy);
    a->x1 = ox; a->y1 = oy; a->x2 = ox + (o ? o->w : 0) - 1; a->y2 = oy + (o ? o->h : 0) - 1;
}
void lv_obj_get_click_area(const lv_obj_t *o, lv_area_t *a)
{
    lv_obj_get_coords(o, a);
    a->x1 -= o ? o->ext_click : 0; a->y1 -= o ? o->ext_click : 0;
    a->x2 += o ? o->ext_click : 0; a->y2 += o ? o->ext_click : 0;
}
void lv_obj_align(lv_obj_t *o, int32_t align, int32_t xo, int32_t yo)
{
    if (o == NULL || o->parent == NULL) return;
    lv_obj_t *p = o->parent;
    int x = 0, y = 0;
    switch (align) {
    case LV_ALIGN_TOP_LEFT: x = 0; y = 0; break;
    case LV_ALIGN_TOP_MID: x = (p->w - o->w) / 2; y = 0; break;
    case LV_ALIGN_TOP_RIGHT: x = p->w - o->w; y = 0; break;
    case LV_ALIGN_BOTTOM_LEFT: x = 0; y = p->h - o->h; break;
    case LV_ALIGN_BOTTOM_MID: x = (p->w - o->w) / 2; y = p->h - o->h; break;
    case LV_ALIGN_BOTTOM_RIGHT: x = p->w - o->w; y = p->h - o->h; break;
    case LV_ALIGN_LEFT_MID: x = 0; y = (p->h - o->h) / 2; break;
    case LV_ALIGN_RIGHT_MID: x = p->w - o->w; y = (p->h - o->h) / 2; break;
    case LV_ALIGN_CENTER: x = (p->w - o->w) / 2; y = (p->h - o->h) / 2; break;
    default: break;
    }
    o->x = x + xo; o->y = y + yo; o->has_pos = 1;
}
void lv_obj_center(lv_obj_t *o) { lv_obj_align(o, LV_ALIGN_CENTER, 0, 0); }
void lv_obj_update_layout(lv_obj_t *o) { (void)o; }
bool lv_obj_is_valid(const lv_obj_t *o) { return o != NULL && o != (lv_obj_t *)-1 && o->used; }
uint32_t lv_obj_get_child_count(const lv_obj_t *o) { return o ? (uint32_t)o->nchild : 0; }
lv_obj_t *lv_obj_get_child(const lv_obj_t *o, int32_t i)
{
    if (o == NULL) return NULL;
    if (i < 0) i = o->nchild + i;
    if (i < 0 || i >= o->nchild) return NULL;
    return o->child[i];
}
lv_obj_t *lv_obj_get_parent(const lv_obj_t *o) { return o ? o->parent : NULL; }
lv_obj_t *lv_obj_get_screen(const lv_obj_t *o) { while (o && o->parent) o = o->parent; return (lv_obj_t *)o; }
void lv_obj_add_flag(lv_obj_t *o, uint32_t f) { if (o) o->flags |= f; }
void lv_obj_remove_flag(lv_obj_t *o, uint32_t f) { if (o) o->flags &= ~f; }
bool lv_obj_has_flag(const lv_obj_t *o, uint32_t f) { return o ? (o->flags & f) != 0 : false; }
void lv_obj_add_state(lv_obj_t *o, uint32_t s) { if (o) o->state |= s; }
void lv_obj_remove_state(lv_obj_t *o, uint32_t s) { if (o) o->state &= ~s; }
bool lv_obj_has_state(const lv_obj_t *o, uint32_t s) { return o ? (o->state & s) != 0 : false; }
void lv_obj_set_user_data(lv_obj_t *o, void *d) { if (o) o->user_data = d; }
void *lv_obj_get_user_data(const lv_obj_t *o) { return o ? o->user_data : NULL; }
void lv_obj_move_foreground(lv_obj_t *o)
{
    if (o == NULL || o->parent == NULL) return;
    lv_obj_t *p = o->parent;
    for (int i = 0; i < p->nchild; i++) {
        if (p->child[i] == o) {
            for (int j = i; j + 1 < p->nchild; j++) p->child[j] = p->child[j + 1];
            p->child[p->nchild - 1] = o;
            return;
        }
    }
}
void lv_obj_move_background(lv_obj_t *o)
{
    if (o == NULL || o->parent == NULL) return;
    lv_obj_t *p = o->parent;
    for (int i = 0; i < p->nchild; i++) {
        if (p->child[i] == o) {
            for (int j = i; j > 0; j--) p->child[j] = p->child[j - 1];
            p->child[0] = o;
            return;
        }
    }
}
#undef lv_color_hex_s
#undef lv_draw_arc_dsc_init
#undef lv_draw_label_dsc_init
#undef lv_draw_rect_dsc_init
#undef lv_obj_fade_in
#undef lv_obj_fade_out
#undef lv_obj_remove_local_style_prop
#undef lv_obj_remove_style_all
#undef lv_obj_set_style_all_noop
#undef lv_obj_set_style_anim
#undef lv_obj_set_style_arc_rounded
#undef lv_obj_set_style_bg_color_reset
#undef lv_obj_set_style_bg_grad
#undef lv_obj_set_style_bg_grad_color
#undef lv_obj_set_style_bg_grad_color2
#undef lv_obj_set_style_bg_grad_dir
#undef lv_obj_set_style_bg_grad_stop2
#undef lv_obj_set_style_bg_image_recolor
#undef lv_obj_set_style_bg_image_recolor_opa
#undef lv_obj_set_style_bg_main_opa
#undef lv_obj_set_style_bg_main_stop2
#undef lv_obj_set_style_bg_opa_reset
#undef lv_obj_set_style_blend_mode
#undef lv_obj_set_style_border_opa
#undef lv_obj_set_style_border_post
#undef lv_obj_set_style_clip_corner
#undef lv_obj_set_style_flex_cross_place
#undef lv_obj_set_style_flex_flow
#undef lv_obj_set_style_flex_grow
#undef lv_obj_set_style_flex_main_place
#undef lv_obj_set_style_flex_track_place
#undef lv_obj_set_style_grid_column_align
#undef lv_obj_set_style_grid_column_dsc_array
#undef lv_obj_set_style_grid_row_align
#undef lv_obj_set_style_grid_row_dsc_array
#undef lv_obj_set_style_image_align
#undef lv_obj_set_style_image_antialias
#undef lv_obj_set_style_image_opa
#undef lv_obj_set_style_image_recolor
#undef lv_obj_set_style_image_recolor_opa
#undef lv_obj_set_style_layout
#undef lv_obj_set_style_line_dash_gap
#undef lv_obj_set_style_line_dash_width
#undef lv_obj_set_style_line_rounded2
#undef lv_obj_set_style_max_height
#undef lv_obj_set_style_max_width
#undef lv_obj_set_style_min_height
#undef lv_obj_set_style_min_width
#undef lv_obj_set_style_opa_layered
#undef lv_obj_set_style_outline_color
#undef lv_obj_set_style_outline_opa
#undef lv_obj_set_style_pad_bottom
#undef lv_obj_set_style_pad_column
#undef lv_obj_set_style_pad_hor
#undef lv_obj_set_style_pad_row
#undef lv_obj_set_style_pad_top
#undef lv_obj_set_style_pad_ver
#undef lv_obj_set_style_shadow_color
#undef lv_obj_set_style_shadow_offset_x
#undef lv_obj_set_style_shadow_offset_y
#undef lv_obj_set_style_shadow_spread
#undef lv_obj_set_style_text_color_reset
#undef lv_obj_set_style_text_letter_space2
#undef lv_obj_set_style_text_line_space
#undef lv_obj_set_style_transform_angle
#undef lv_obj_set_style_transform_scale
#undef lv_obj_set_style_transform_width
#undef lv_obj_set_style_translate_x
#undef lv_obj_set_style_translate_y
#undef lv_style_init
#undef lv_style_reset
#undef lv_style_set_anim_duration
#undef lv_style_set_arc_color
#undef lv_style_set_arc_opa
#undef lv_style_set_arc_rounded
#undef lv_style_set_arc_width
#undef lv_style_set_bg_color
#undef lv_style_set_bg_grad
#undef lv_style_set_bg_grad_color
#undef lv_style_set_bg_grad_dir
#undef lv_style_set_bg_grad_stop
#undef lv_style_set_bg_image_opa
#undef lv_style_set_bg_image_recolor
#undef lv_style_set_bg_image_recolor_opa
#undef lv_style_set_bg_image_src
#undef lv_style_set_bg_image_tiled
#undef lv_style_set_bg_main_stop
#undef lv_style_set_bg_opa
#undef lv_style_set_border_color
#undef lv_style_set_border_side
#undef lv_style_set_border_width
#undef lv_style_set_height
#undef lv_style_set_image_opa
#undef lv_style_set_img_opa
#undef lv_style_set_line_color
#undef lv_style_set_line_opa
#undef lv_style_set_line_rounded
#undef lv_style_set_line_width
#undef lv_style_set_max_height
#undef lv_style_set_min_height
#undef lv_style_set_opa
#undef lv_style_set_outline_color
#undef lv_style_set_outline_opa
#undef lv_style_set_outline_pad
#undef lv_style_set_outline_width
#undef lv_style_set_pad_all
#undef lv_style_set_pad_bottom
#undef lv_style_set_pad_column
#undef lv_style_set_pad_left
#undef lv_style_set_pad_right
#undef lv_style_set_pad_row
#undef lv_style_set_pad_top
#undef lv_style_set_radius
#undef lv_style_set_shadow_opa
#undef lv_style_set_shadow_width
#undef lv_style_set_text_align
#undef lv_style_set_text_color
#undef lv_style_set_text_font
#undef lv_style_set_text_letter_space
#undef lv_style_set_text_opa
#undef lv_style_set_width
void lv_obj_remove_style_all(lv_obj_t *o)
{
    if (o == NULL) return;
    /* LVGL's lv_obj_remove_style_all clears local styles and the default
     * theme styles for the object: the background and every non-inherited
     * property become transparent/default.  Flags, position and size stay. */
    o->bg_opa = LV_OPA_TRANSP; o->bg_color = 0; o->has_bg_color = 0;
    o->border_w = 0; o->radius = 0; o->pad_all = 0; o->opa = LV_OPA_COVER;
}
void lv_obj_set_style_bg_color(lv_obj_t *o, lv_color_t v, uint32_t sel) { (void)sel; if (o) { uint32_t c = ((uint32_t)v.red << 11) | ((uint32_t)v.green << 5) | v.blue; o->bg_color = c; o->has_bg_color = 1; } }
void lv_obj_set_style_bg_opa(lv_obj_t *o, uint8_t v, uint32_t sel) { (void)sel; if (o) o->bg_opa = (v <= LV_OPA_100) ? v : LV_OPA_COVER; }
void lv_obj_set_style_bg_image_opa(lv_obj_t *o, uint8_t v, uint32_t sel) { (void)sel; if (o) o->bg_image_opa = v; }
void lv_obj_set_style_opa(lv_obj_t *o, uint8_t v, uint32_t sel) { (void)sel; if (o) o->opa = v; }
void lv_obj_set_style_radius(lv_obj_t *o, int32_t v, uint32_t sel) { (void)sel; if (o) o->radius = v; }
void lv_obj_set_style_border_width(lv_obj_t *o, int32_t v, uint32_t sel) { (void)sel; if (o) o->border_w = v; }
void lv_obj_set_style_pad_all(lv_obj_t *o, int32_t v, uint32_t sel) { (void)sel; if (o) o->pad_all = v; }
void lv_obj_set_style_text_font(lv_obj_t *o, const lv_font_t *v, uint32_t sel) { (void)sel; if (o) o->font = v; }
#define P15_STYLE_NOOP(name) void name(lv_obj_t *o, int32_t v, uint32_t sel) { (void)o; (void)v; (void)sel; }
#define P15_STYLE_NOOP_C(name) void name(lv_obj_t *o, lv_color_t v, uint32_t sel) { (void)o; (void)v; (void)sel; }
#define P15_STYLE_NOOP_U8(name) void name(lv_obj_t *o, uint8_t v, uint32_t sel) { (void)o; (void)v; (void)sel; }
#define P15_STYLE_NOOP_PTR(name) void name(lv_obj_t *o, const void *v, uint32_t sel) { (void)o; (void)v; (void)sel; }
#define P15_STYLE_NOOP_B(name) void name(lv_obj_t *o, bool v, uint32_t sel) { (void)o; (void)v; (void)sel; }
P15_STYLE_NOOP_U8(lv_obj_set_style_bg_image_recolor_opa)
P15_STYLE_NOOP_C(lv_obj_set_style_bg_grad_color)
P15_STYLE_NOOP_U8(lv_obj_set_style_bg_main_opa)
P15_STYLE_NOOP_C(lv_obj_set_style_border_color)
P15_STYLE_NOOP_U8(lv_obj_set_style_border_opa)
P15_STYLE_NOOP(lv_obj_set_style_shadow_width)
P15_STYLE_NOOP_U8(lv_obj_set_style_shadow_opa)
P15_STYLE_NOOP(lv_obj_set_style_outline_width)
P15_STYLE_NOOP(lv_obj_set_style_outline_pad)
P15_STYLE_NOOP(lv_obj_set_style_pad_top)
P15_STYLE_NOOP(lv_obj_set_style_pad_bottom)
P15_STYLE_NOOP(lv_obj_set_style_pad_left)
P15_STYLE_NOOP(lv_obj_set_style_pad_right)
P15_STYLE_NOOP(lv_obj_set_style_pad_row)
P15_STYLE_NOOP(lv_obj_set_style_pad_column)
P15_STYLE_NOOP(lv_obj_set_style_pad_gap)
P15_STYLE_NOOP(lv_obj_set_style_width)
P15_STYLE_NOOP(lv_obj_set_style_height)
P15_STYLE_NOOP(lv_obj_set_style_min_width)
P15_STYLE_NOOP(lv_obj_set_style_min_height)
P15_STYLE_NOOP(lv_obj_set_style_max_width)
P15_STYLE_NOOP(lv_obj_set_style_max_height)
P15_STYLE_NOOP_C(lv_obj_set_style_text_color)
P15_STYLE_NOOP_U8(lv_obj_set_style_text_opa)
P15_STYLE_NOOP(lv_obj_set_style_text_align)
P15_STYLE_NOOP(lv_obj_set_style_text_letter_space)
P15_STYLE_NOOP(lv_obj_set_style_line_width)
P15_STYLE_NOOP_C(lv_obj_set_style_line_color)
P15_STYLE_NOOP_U8(lv_obj_set_style_line_opa)
P15_STYLE_NOOP_B(lv_obj_set_style_line_rounded)
P15_STYLE_NOOP(lv_obj_set_style_arc_width)
P15_STYLE_NOOP_C(lv_obj_set_style_arc_color)
P15_STYLE_NOOP_U8(lv_obj_set_style_arc_opa)
P15_STYLE_NOOP_PTR(lv_obj_set_style_bg_image_src)
P15_STYLE_NOOP_B(lv_obj_set_style_bg_image_tiled)
P15_STYLE_NOOP(lv_obj_set_style_bg_main_stop)
P15_STYLE_NOOP(lv_obj_set_style_bg_grad_stop)
P15_STYLE_NOOP_B(lv_obj_set_style_clip_corner)
P15_STYLE_NOOP(lv_obj_set_style_border_side)
P15_STYLE_NOOP(lv_obj_set_style_blend_mode)
void lv_obj_set_style_anim_duration(lv_obj_t *o, uint32_t v, uint32_t sel) { (void)o; (void)v; (void)sel; }
P15_STYLE_NOOP(lv_obj_set_style_transform_width)
P15_STYLE_NOOP(lv_obj_set_style_transform_height)
P15_STYLE_NOOP(lv_obj_set_style_flex_flow)
P15_STYLE_NOOP(lv_obj_set_style_line_dash_width)
uint32_t lv_obj_get_style_bg_opa(const lv_obj_t *o, uint32_t part) { (void)part; return o ? o->bg_opa : 0; }
uint32_t lv_obj_get_style_opa(const lv_obj_t *o, uint32_t part) { (void)part; return o ? o->opa : 255; }
void lv_obj_set_flex_flow(lv_obj_t *o, int32_t f) { (void)o; (void)f; }
void lv_obj_set_flex_align(lv_obj_t *o, int32_t a, int32_t b, int32_t c) { (void)o; (void)a; (void)b; (void)c; }
int32_t lv_obj_get_scroll_y(lv_obj_t *o) { (void)o; return 0; }
int32_t lv_obj_get_scroll_top(lv_obj_t *o) { (void)o; return 0; }
int32_t lv_obj_get_scroll_bottom(lv_obj_t *o) { (void)o; return 0; }
void lv_obj_scroll_to_y(lv_obj_t *o, int32_t y, int32_t a) { (void)o; (void)y; (void)a; }
void lv_obj_scroll_to_view_recursive(lv_obj_t *o, int32_t a) { (void)o; (void)a; }
void lv_obj_add_event_cb(lv_obj_t *o, lv_event_cb_t cb, int32_t filter, void *ud)
{
    if (o == NULL) return;
    for (int i = 0; i < o->nev; i++) if (o->ev[i].cb == cb && o->ev[i].filter == filter) { o->ev[i].ud = ud; return; }
    if (o->nev < P15_MAX_EVENTS) { o->ev[o->nev].cb = cb; o->ev[o->nev].filter = filter; o->ev[o->nev].ud = ud; o->nev++; }
}
void lv_obj_remove_event_cb(lv_obj_t *o, lv_event_cb_t cb)
{
    if (o == NULL) return;
    for (int i = 0; i < o->nev; i++) {
        if (o->ev[i].cb == cb) {
            for (int j = i; j + 1 < o->nev; j++) o->ev[j] = o->ev[j + 1];
            o->nev--; return;
        }
    }
}
struct _lv_event_t { lv_obj_t *target; lv_obj_t *cur; int32_t code; void *param; void *ud; };
void lv_obj_send_event(lv_obj_t *o, int32_t code, void *param)
{
    if (o == NULL) return;
    for (int i = 0; i < o->nev; i++) {
        if (o->ev[i].filter == LV_EVENT_ALL || o->ev[i].filter == code) {
            lv_event_t e = { o, o, code, param, o->ev[i].ud };
            o->ev[i].cb(&e);
        }
    }
}
int p15_obj_fire_event(int id, int code)
{
    for (int i = 0; i < P15_MAX_OBJS; i++) if (g_objs[i].used && g_objs[i].id == id) { lv_obj_send_event(&g_objs[i], code, NULL); return 1; }
    return 0;
}
void *lv_event_get_user_data(lv_event_t *e) { return e ? e->ud : NULL; }
lv_obj_t *lv_event_get_target(lv_event_t *e) { return e ? e->target : NULL; }
lv_obj_t *lv_event_get_current_target(lv_event_t *e) { return e ? e->cur : NULL; }
lv_obj_t *lv_event_get_target_obj(lv_event_t *e) { return e ? e->target : NULL; }
lv_event_code_t lv_event_get_code(lv_event_t *e) { return e ? e->code : 0; }
static lv_layer_t g_draw_layer;
lv_layer_t *lv_event_get_layer(lv_event_t *e) { (void)e; g_draw_layer._clip_area.x1 = 0; g_draw_layer._clip_area.y1 = 0; g_draw_layer._clip_area.x2 = 719; g_draw_layer._clip_area.y2 = 719; return &g_draw_layer; }
void lv_draw_line(lv_layer_t *l, const void *d) { (void)l; (void)d; }
#define P15_DRAW_NOOP(name) void name(lv_layer_t *l, const void *d) { (void)l; (void)d; }
P15_DRAW_NOOP(lv_draw_rect)
P15_DRAW_NOOP(lv_draw_arc)
void lv_draw_line_dsc_init(void *d) { memset(d, 0, sizeof(lv_draw_line_dsc_t)); }
void lv_draw_rect_dsc_init(void *d) { (void)d; }
void lv_draw_arc_dsc_init(void *d) { (void)d; }
void lv_draw_label_dsc_init(void *d) { (void)d; }
int32_t lv_obj_get_ext_draw_size(const lv_obj_t *o) { return o ? o->ext_draw : 0; }
void lv_obj_invalidate(const lv_obj_t *o) { (void)o; }
void lv_obj_invalidate_area(const lv_obj_t *o, const lv_area_t *a) { (void)o; (void)a; }
void lv_obj_add_style(lv_obj_t *o, const void *s, uint32_t sel) { (void)o; (void)s; (void)sel; }
void lv_obj_remove_style(lv_obj_t *o, const void *s, uint32_t sel) { (void)o; (void)s; (void)sel; }
void lv_obj_invalidate_area2(lv_obj_t *o, lv_area_t *a) { (void)o; (void)a; }
void lv_refr_now(lv_display_t *d) { (void)d; }
lv_obj_t *lv_obj_get_group(const lv_obj_t *o) { (void)o; return NULL; }
lv_display_t *lv_obj_get_display(const lv_obj_t *o) { (void)o; return NULL; }
void lv_obj_redraw(lv_obj_t *o, lv_layer_t *l) { (void)o; (void)l; }
void lv_event_set_ext_draw_size(lv_event_t *e, int32_t s) { (void)e; (void)s; }
void lv_obj_set_ext_click_area(lv_obj_t *o, int32_t s) { if (o) o->ext_click = s; }
void lv_obj_set_scrollbar_mode(lv_obj_t *o, int32_t m) { (void)o; (void)m; }
void lv_obj_update_flag(lv_obj_t *o, uint32_t f, bool v) { if (o) { if (v) o->flags |= f; else o->flags &= ~f; } }
lv_color_t lv_color_hex(uint32_t c) { lv_color_t r; r.red = (uint16_t)((c >> 19) & 0x1f); r.green = (uint16_t)((c >> 10) & 0x3f); r.blue = (uint16_t)((c >> 3) & 0x1f); return r; }
/* label */
void lv_label_set_text(lv_obj_t *o, const char *t) { if (o) snprintf(o->text, sizeof(o->text), "%s", t ? t : ""); }
void lv_label_set_text_fmt(lv_obj_t *o, const char *fmt, ...) { if (o) { va_list ap; va_start(ap, fmt); vsnprintf(o->text, sizeof(o->text), fmt, ap); va_end(ap); } }
void lv_label_set_long_mode(lv_obj_t *o, int32_t m) { if (o) o->long_mode = m; }
void lv_label_set_text_static(lv_obj_t *o, const char *t) { lv_label_set_text(o, t); }
char *lv_label_get_text(const lv_obj_t *o) { return o ? (char *)o->text : NULL; }
/* image */
void lv_image_set_src(lv_obj_t *o, const void *s) { if (o) o->img_src = s; }
void lv_image_set_inner_align(lv_obj_t *o, int32_t a) { (void)o; (void)a; }
void lv_image_set_scale(lv_obj_t *o, uint32_t z) { if (o) o->img_scale = z; }
void lv_image_set_pivot(lv_obj_t *o, int32_t x, int32_t y) { (void)o; (void)x; (void)y; }
void lv_image_set_offset_x(lv_obj_t *o, int32_t x) { (void)o; (void)x; }
void lv_image_set_offset_y(lv_obj_t *o, int32_t y) { (void)o; (void)y; }
void lv_image_cache_drop(const void *s) { (void)s; }
void lv_image_set_antialias(lv_obj_t *o, bool e) { (void)o; (void)e; }
void lv_image_set_rotation(lv_obj_t *o, int32_t a) { (void)o; (void)a; }
void lv_slider_set_value(lv_obj_t *o, int32_t v, int32_t a) { (void)a; if (o) o->slider_value = v; }
int32_t lv_slider_get_value(const lv_obj_t *o) { return o ? o->slider_value : 0; }
void lv_slider_set_range(lv_obj_t *o, int32_t lo, int32_t hi) { if (o) { o->slider_min = lo; o->slider_max = hi; } }
/* timers: update_ui is the LVGL timer the firmware creates.  The harness
 * calls it explicitly (p15_tick) instead of running an event loop. */
lv_timer_t *lv_timer_create(lv_timer_cb_t cb, uint32_t period, void *ud)
{
    if (g_ntimers >= 32) return NULL;
    struct _lv_timer_t *t = &g_timer_objs[g_ntimers];
    t->cb = cb; t->period = period; t->ud = ud; t->paused = 0; t->last_ms = lv_tick_get();
    g_timers[g_ntimers] = t;
    g_ntimers++;
    return t;
}
void lv_timer_delete(lv_timer_t *t) { (void)t; }
void lv_timer_pause(lv_timer_t *t) { if (t) t->paused = 1; }
void lv_timer_resume(lv_timer_t *t) { if (t) t->paused = 0; }
void lv_timer_set_period(lv_timer_t *t, uint32_t p) { if (t) t->period = p; }
void lv_timer_ready(lv_timer_t *t) { (void)t; }
int p15_timer_count(void) { return g_ntimers; }
int p15_run_timers(void)
{
    int ran = 0;
    for (int i = 0; i < g_ntimers; i++) {
        if (g_timers[i] && !g_timers[i]->paused) { g_timers[i]->cb(g_timers[i]); ran++; }
    }
    return ran;
}
void p15_timer_set_paused(int idx, int paused)
{
    if (idx >= 0 && idx < g_ntimers && g_timers[idx]) g_timers[idx]->paused = paused;
}

/* ---- usb_link stub: records requests, serves queued responses ---------- */
int g_p15_lvgl_errors = 0; char g_p15_lvgl_error[256];
int g_p15_brightness_calls = 0; int g_p15_brightness_last = -1;
void p15_note_brightness(int pct) { g_p15_brightness_calls++; g_p15_brightness_last = pct; }
static int g_link_state = LINK_STATE_PAIRED;
static int g_link_secret = 1;
static int g_stop_available = 0, g_stop_state = 0, g_stop_active = 0, g_stop_press_ok = 0;
static uint32_t g_stop_generation = 0;
static int g_stop_press_calls = 0, g_stop_observed_calls = 0;
static int g_req_count = 0;
static char g_req_last_path[128], g_req_last_body[1024];
static char g_req_log[64][512]; static int g_req_log_n = 0;
static char g_resp_body[LINK_RESPONSE_SLOTS][LINK_RESP_BODY_MAX];
static char g_resp_default[LINK_RESP_BODY_MAX];
#define P15_Q_MAX 64
static struct { char match[128]; int status; char body[LINK_RESP_BODY_MAX]; } g_q[P15_Q_MAX];
static int g_q_n = 0;
void p15_q_add(const char *match, int status, const char *body)
{
    int i = g_q_n < P15_Q_MAX ? g_q_n++ : P15_Q_MAX - 1;
    snprintf(g_q[i].match, sizeof(g_q[i].match), "%s", match ? match : "");
    g_q[i].status = status;
    snprintf(g_q[i].body, sizeof(g_q[i].body), "%s", body ? body : "");
}
int p15_q_take(const char *path, const char *body, char *out, size_t cap, int *status)
{
    char key[640];
    snprintf(key, sizeof(key), "%s %s", path ? path : "", body ? body : "");
    for (int i = 0; i < g_q_n; i++) {
        if (g_q[i].match[0] == '\0' || strstr(key, g_q[i].match) != NULL) {
            *status = g_q[i].status;
            snprintf(out, cap, "%s", g_q[i].body);
            for (int j = i; j + 1 < g_q_n; j++) g_q[j] = g_q[j + 1];
            g_q_n--;
            return 1;
        }
    }
    (void)g_resp_default;
    return 0;
}
int g_resp_body_cap = LINK_RESP_BODY_MAX;
static link_state_cb_t g_state_cb = NULL;
#include "usb_link.h"
esp_err_t usb_link_start(void) { return ESP_OK; }
int usb_link_response_pool_init(void)
{
    /* production usb_link.c marks the pool ready after a successful pool
     * init; the stand-in mirrors that signal so the firmware's health-gated
     * request path is open as on the board. */
    extern void p15_harness_mark_pool_ready(void);
    p15_harness_mark_pool_ready();
    return 0;
}
char *usb_link_response_buffer(int slot) { return (slot >= 0 && slot < LINK_RESPONSE_SLOTS) ? g_resp_body[slot] : NULL; }
size_t usb_link_response_capacity(int slot) { (void)slot; return (size_t)g_resp_body_cap; }
bool usb_link_response_bind(link_response_t *out, int slot)
{
    if (out == NULL || slot < 0 || slot >= LINK_RESPONSE_SLOTS) return false;
    out->status = 0; out->body = g_resp_body[slot]; out->body_cap = (size_t)g_resp_body_cap;
    return g_resp_body_cap >= 64;
}
int usb_link_response_pool_failed(void) { return 0; }
esp_err_t usb_link_pending_status(void) { return ESP_OK; }
link_state_t usb_link_state(void) { return (link_state_t)g_link_state; }
const char *usb_link_pair_code(void) { return ""; }
bool usb_link_has_secret(void) { return g_link_secret != 0; }
int64_t usb_link_last_rx_ms(void) { return g_now_us / 1000; }
int64_t usb_link_last_ok_rx_ms(void) { return g_now_us / 1000; }
int64_t usb_link_last_auth_error_ms(void) { return 0; }
void usb_link_set_state_cb(link_state_cb_t cb) { g_state_cb = cb; }
void usb_link_set_bin_cb(link_bin_cb_t cb) { (void)cb; }
void usb_link_perf_snapshot(usb_link_perf_t *out) { if (out) memset(out, 0, sizeof(*out)); }
size_t usb_link_perf_history_snapshot(usb_link_perf_history_entry_t *out, size_t max, uint16_t *last)
{ (void)out; (void)max; if (last) *last = 0; return 0; }
bool usb_link_stop_press(void)
{
    g_stop_press_calls++;
    if (!g_stop_press_ok) return false;
    g_stop_active = 1;
    return true;
}
finder_stop_press_result_t usb_link_stop_last_result(void)
{
    return g_stop_press_ok ? FINDER_STOP_PRESS_STARTED : FINDER_STOP_PRESS_UNAVAILABLE;
}
bool usb_link_stop_active(void) { return g_stop_active != 0; }
bool usb_link_stop_available(void) { return g_stop_available != 0; }
bool usb_link_sync_available(void) { return g_stop_available != 0; }
bool usb_link_sim_capability(usb_link_sim_capability_t *out)
{
    if (out) { out->stop = g_stop_available != 0; out->sync = g_stop_available != 0; out->link_generation = 1; }
    return g_stop_available != 0;
}
uint32_t usb_link_link_generation(void) { return g_stop_generation; }
void usb_link_stop_status(usb_link_stop_status_t *out)
{
    if (out) { out->state = (finder_stop_state_t)g_stop_state; out->active = g_stop_active != 0; out->generation = g_stop_generation; }
}
void usb_link_stop_ui_observed(uint32_t generation)
{
    g_stop_observed_calls++;
    if (g_stop_active && generation != 0 && generation == g_stop_generation) { /* stays active until harness releases */ }
    (void)generation;
}
esp_err_t usb_link_request(const char *method, const char *path, const char *body_json,
                           const char *preview_session, bool force_full,
                           link_response_t *out, int timeout_ms, usb_link_perf_t *out_perf)
{
    (void)method; (void)preview_session; (void)force_full; (void)timeout_ms;
    if (out_perf) memset(out_perf, 0, sizeof(*out_perf));
    g_req_count++;
    snprintf(g_req_last_path, sizeof(g_req_last_path), "%s", path ? path : "");
    snprintf(g_req_last_body, sizeof(g_req_last_body), "%s", body_json ? body_json : "");
    if (g_req_log_n < 64) snprintf(g_req_log[g_req_log_n++], 512, "%.127s %.400s", path ? path : "", body_json ? body_json : "");
    if (out == NULL || out->body == NULL) return ESP_FAIL;
    /* (the stand-in has one contiguous pool; the slot only guarded its size) */
    char *rb = out->body;
    size_t cap = out->body_cap ? out->body_cap : 64;
    int st = 200;
    extern int p15_q_take(const char *path, const char *body, char *out, size_t cap, int *status);
    if (p15_q_take(g_req_last_path, g_req_last_body, rb, cap, &st)) {
    } else {
        st = 500;
        snprintf(rb, cap, "{\"ok\":false,\"error\":{\"code\":\"phase15r4a4_no_canned_response\",\"message\":\"no canned response for %s\"}}", g_req_last_path);
    }
    out->status = st;
    return ESP_OK;
}
void p15_set_sim_stop(int available, int state, int active, uint32_t gen, int press_ok)
{ g_stop_available = available; g_stop_state = state; g_stop_active = active; g_stop_generation = gen; g_stop_press_ok = press_ok; }
void p15_set_link(int state, int secret) { g_link_state = state; g_link_secret = secret; }
int p15_usb_link_stop_press_calls(void) { return g_stop_press_calls; }
int p15_usb_link_stop_ui_observed_calls(void) { return g_stop_observed_calls; }
int p15_usb_link_request_count(void) { return g_req_count; }
const char *p15_usb_link_last_path(void) { return g_req_last_path; }
const char *p15_usb_link_last_body(void) { return g_req_last_body; }
void p15_usb_set_body_cap(int cap) { g_resp_body_cap = cap; }
void p15_usb_resp_reset(void) { g_q_n = 0; }
void p15_usb_set_default(int status, const char *body) { (void)status; (void)body; }
void p15_usb_push_response(int status, const char *body)
{
    /* responses are matched to requests by (path prefix, command); the
     * request stub consumes the first matching queued entry. */
    extern void p15_q_add(const char *match, int status, const char *body);
    p15_q_add("", status, body);
}
void p15_usb_clear_log(void) { g_req_log_n = 0; g_req_count = 0; g_req_last_path[0] = 0; g_req_last_body[0] = 0; }
int p15_usb_log_count(void) { return g_req_log_n; }
const char *p15_usb_log_get(int i) { return (i >= 0 && i < g_req_log_n) ? g_req_log[i] : ""; }
int p15_usb_pending_status(void) { return 0; }
void p15_usb_link_reset(void) { g_resp_body_cap = LINK_RESP_BODY_MAX; usb_link_perf_t *p = NULL; (void)p; }
int g_p15_last_slot = 0;

/* ---- LVGL stand-in inspection ---- */
static int p15_root_of(const lv_obj_t *o)
{
    const lv_obj_t *r = o;
    while (r && r->parent) r = r->parent;
    if (r == &g_screen_obj) return 0;
    if (r == &g_layer_top_obj) return 1;
    if (r == &g_layer_sys_obj) return 2;
    return 0;
}
static int p15_visible(const lv_obj_t *o)
{
    for (const lv_obj_t *p = o; p != NULL; p = p->parent) {
        if (p->flags & LV_OBJ_FLAG_HIDDEN) return 0;
        if (p->opa == LV_OPA_TRANSP) return 0;
    }
    return 1;
}
static int p15_has_clip_ancestor(const lv_obj_t *o)
{
    for (const lv_obj_t *p = o->parent; p != NULL; p = p->parent) {
        if (p->flags & LV_OBJ_FLAG_SCROLLABLE) return 1;
    }
    return 0;
}
static int p15_clipped(const lv_obj_t *o, int ox, int oy)
{
    int x1 = ox, y1 = oy, x2 = ox + o->w - 1, y2 = oy + o->h - 1;
    for (const lv_obj_t *p = o->parent; p != NULL; p = p->parent) {
        if (!(p->flags & LV_OBJ_FLAG_SCROLLABLE)) continue;
        int px, py;
        abs_origin(p, &px, &py);
        int px2 = px + p->w - 1, py2 = py + p->h - 1;
        if (x1 < px || y1 < py || x2 > px2 || y2 > py2) return 1;
    }
    return 0;
}
int p15_obj_count(void)
{
    int n = 3;
    for (int i = 0; i < P15_MAX_OBJS; i++) if (g_objs[i].used) n++;
    return n;
}
static lv_obj_t *p15_nth_obj(int idx)
{
    if (idx == 0) return &g_screen_obj;
    if (idx == 1) return &g_layer_top_obj;
    if (idx == 2) return &g_layer_sys_obj;
    int k = 2;
    for (int i = 0; i < P15_MAX_OBJS; i++) {
        if (g_objs[i].used) { k++; if (k == idx) return &g_objs[i]; }
    }
    return NULL;
}
int p15_obj_get(int idx, p15_obj_info_t *out)
{
    lv_obj_t *o = p15_nth_obj(idx);
    if (o == NULL) return 0;
    memset(out, 0, sizeof(*out));
    int ox, oy;
    abs_origin(o, &ox, &oy);
    out->id = o->id; out->kind = o->kind;
    out->parent_id = o->parent ? o->parent->id : 0;
    out->x = ox; out->y = oy; out->w = o->w; out->h = o->h;
    out->lx = o->x; out->ly = o->y;
    out->flags = o->flags;
    out->bg_opa = o->bg_opa; out->opa = o->opa;
    out->bg_color = o->bg_color; out->has_bg_color = o->has_bg_color;
    out->visible = p15_visible(o);
    out->clickable = (o->flags & LV_OBJ_FLAG_CLICKABLE) && out->visible;
    out->child_index = -1;
    if (o->parent) for (int i = 0; i < o->parent->nchild; i++) if (o->parent->child[i] == o) out->child_index = i;
    out->nchild = o->nchild;
    out->clipped_by_parent = p15_clipped(o, ox, oy);
    snprintf(out->text, sizeof(out->text), "%s", o->text);
    out->root = p15_root_of(o);
    return 1;
}
int p15_obj_index_of(int id)
{
    int n = p15_obj_count();
    for (int i = 0; i < n; i++) { lv_obj_t *o = p15_nth_obj(i); if (o && o->id == id) return i; }
    return -1;
}
/* LVGL 9 hit order (lv_indev_search_obj): layer_sys, layer_top, screen;
 * within an object, children in reverse creation/z order first, then the
 * object itself if it is clickable and the point is inside its coords;
 * hidden objects (and hidden subtrees) are skipped. */
static lv_obj_t *p15_search(lv_obj_t *o, int x, int y)
{
    if (o == NULL || (o->flags & LV_OBJ_FLAG_HIDDEN)) return NULL;
    if (o->opa == LV_OPA_TRANSP) return NULL;
    int ox, oy;
    abs_origin(o, &ox, &oy);
    int in = (x >= ox && x < ox + o->w && y >= oy && y < oy + o->h);
    if (in || (o->flags & LV_OBJ_FLAG_OVERFLOW_VISIBLE)) {
        for (int i = o->nchild - 1; i >= 0; i--) {
            lv_obj_t *r = p15_search(o->child[i], x, y);
            if (r != NULL) return r;
        }
    }
    if (!in) return NULL;
    if (!(o->flags & LV_OBJ_FLAG_CLICKABLE)) return NULL;
    lv_area_t a;
    lv_obj_get_click_area(o, &a);
    if (x >= a.x1 && x <= a.x2 && y >= a.y1 && y <= a.y2) return o;
    return NULL;
}
int (*p15_hit_check_hook)(int x, int y, int hit_oid) = NULL;
int p15_obj_id(const lv_obj_t *o) { return o ? o->id : 0; }
int p15_hit_test(int x, int y)
{
    lv_obj_t *roots[3] = { &g_layer_sys_obj, &g_layer_top_obj, &g_screen_obj };
    int id = 0;
    for (int i = 0; i < 3; i++) {
        lv_obj_t *r = p15_search(roots[i], x, y);
        if (r != NULL) { id = r->id; break; }
    }
    if (p15_hit_check_hook != NULL) (void)p15_hit_check_hook(x, y, id);
    return id;
}
void p15_set_screen(int w, int h) { g_screen_obj.w = w; g_screen_obj.h = h; }
