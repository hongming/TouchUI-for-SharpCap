/* 15R4A-4 host-only LVGL stand-in for the real firmware/main/main.c UI.
 *
 * NOT LVGL and NOT a renderer: it records the object tree, geometry,
 * hierarchy, visibility, clickability, opacity/background, the screen-space
 * coordinate of every object and the LVGL z-order.  The firmware main.c
 * (unmodified) is compiled against this header on the host; the layout and
 * coordinate functions it calls are the real product code.  No pixel-level
 * rendering is performed.
 */
#ifndef PHASE15R4A4_LVGL_STAND_IN_H
#define PHASE15R4A4_LVGL_STAND_IN_H

#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>

typedef int16_t lv_coord_t;
typedef uint16_t lv_color16_t;
typedef struct { lv_color16_t blue : 5; lv_color16_t green : 6; lv_color16_t red : 5; } lv_color_t;
typedef struct { int32_t x1, y1, x2, y2; } lv_area_t;
typedef struct { int32_t x, y; } lv_point_t;
typedef struct _lv_obj_t lv_obj_t;
typedef struct _lv_display_t lv_display_t;
typedef struct _lv_indev_t lv_indev_t;
typedef struct _lv_timer_t lv_timer_t;
typedef struct _lv_event_t lv_event_t;
typedef struct _lv_obj_class_t lv_obj_class_t;
typedef struct _lv_font_t lv_font_t;
struct _lv_font_t { int dummy; };
typedef struct _lv_object_t lv_object_t;
typedef struct _lv_layer_t lv_layer_t;
typedef int32_t lv_event_code_t;
void lv_draw_line(lv_layer_t *layer, const void *dsc);
void lv_draw_rect(lv_layer_t *layer, const void *dsc);
void lv_draw_arc(lv_layer_t *layer, const void *dsc);
struct _lv_layer_t { lv_area_t _clip_area; };
typedef uint8_t lv_style_selector_t;
typedef uint32_t lv_image_align_t;
typedef struct { int32_t width; lv_color_t color; int32_t opa; uint8_t round_start, round_end, raw_end; lv_point_t p1, p2; } lv_draw_line_dsc_t;

#define LV_OPA_TRANSP 0
#define LV_OPA_COVER  255
#define LV_OPA_10 25
#define LV_OPA_20 51
#define LV_OPA_50 127
#define LV_OPA_60 153
#define LV_OPA_70 179
#define LV_OPA_80 204
#define LV_OPA_90 229
#define LV_OPA_100 255

#define LV_RADIUS_CIRCLE 0x7FFF
#define LV_PCT(x) ((x) | 0x8000)
#define LV_SIZE_CONTENT 0x2001

#define LV_PART_MAIN 0x000000
#define LV_PART_KNOB 0x030000
#define LV_PART_INDICATOR 0x020000
#define LV_PART_ITEMS 0x050000
#define LV_PART_CURSOR 0x070000
#define LV_PART_SCROLLBAR 0x010000

#define LV_OBJ_FLAG_HIDDEN           (1ULL << 0)
#define LV_OBJ_FLAG_CLICKABLE        (1ULL << 1)
#define LV_OBJ_FLAG_CLICK_FOCUSABLE  (1ULL << 2)
#define LV_OBJ_FLAG_CHECKABLE        (1ULL << 3)
#define LV_OBJ_FLAG_SCROLLABLE       (1ULL << 4)
#define LV_OBJ_FLAG_SCROLL_ELASTIC   (1ULL << 5)
#define LV_OBJ_FLAG_SCROLL_MOMENTUM  (1ULL << 6)
#define LV_OBJ_FLAG_SCROLL_CHAIN     (1ULL << 7)
#define LV_OBJ_FLAG_SCROLLABLE_ALL   (1ULL << 8)
#define LV_OBJ_FLAG_SCROLL_ONE       (1ULL << 9)
#define LV_OBJ_FLAG_SCROLL_ON_FOCUS  (1ULL << 10)
#define LV_OBJ_FLAG_SCROLL_WITH_ARROW (1ULL << 11)
#define LV_OBJ_FLAG_SNAPPABLE        (1ULL << 12)
#define LV_OBJ_FLAG_PRESS_LOCK       (1ULL << 13)
#define LV_OBJ_FLAG_EVENT_BUBBLE     (1ULL << 14)
#define LV_OBJ_FLAG_GESTURE_BUBBLE   (1ULL << 15)
#define LV_OBJ_FLAG_ADV_HITTEST      (1ULL << 16)
#define LV_OBJ_FLAG_IGNORE_LAYOUT    (1ULL << 17)
#define LV_OBJ_FLAG_FLOATING         (1ULL << 18)
#define LV_OBJ_FLAG_OVERFLOW_VISIBLE (1ULL << 19)
#define LV_OBJ_FLAG_FLEX_IN_NEW_TRACK (1ULL << 20)
#define LV_OBJ_FLAG_LAYOUT_1         (1ULL << 21)
#define LV_OBJ_FLAG_LAYOUT_2         (1ULL << 22)
#define LV_OBJ_FLAG_WIDGET_1         (1ULL << 23)
#define LV_OBJ_FLAG_WIDGET_2         (1ULL << 24)
#define LV_OBJ_FLAG_USER_1           (1ULL << 25)
#define LV_OBJ_FLAG_USER_4           (1ULL << 28)

#define LV_STATE_DEFAULT 0x0000
#define LV_STATE_PRESSED 0x0020
#define LV_STATE_FOCUSED 0x0002
#define LV_STATE_FOCUS_KEY 0x0004
#define LV_ANIM_OFF 0
#define LV_ANIM_ON 1
#define LV_IMAGE_HEADER_MAGIC 0x19
#define LV_COLOR_FORMAT_RGB565 0x12
#define LV_STATE_DISABLED 0x0080

#define LV_EVENT_ALL 0
#define LV_EVENT_PRESSED 1
#define LV_EVENT_PRESSING 2
#define LV_EVENT_PRESS_LOST 3
#define LV_EVENT_SHORT_CLICKED 4
#define LV_EVENT_LONG_PRESSED 5
#define LV_EVENT_LONG_PRESSED_REPEAT 6
#define LV_EVENT_CLICKED 7
#define LV_EVENT_RELEASED 8
#define LV_EVENT_SCROLL_BEGIN 9
#define LV_EVENT_READY 10
#define LV_EVENT_CANCEL 11
#define LV_EVENT_DELETE 12
#define LV_EVENT_VALUE_CHANGED 28
#define LV_EVENT_REFR_EXT_DRAW_SIZE 29
#define LV_EVENT_DRAW_MAIN_BEGIN 30
#define LV_EVENT_DRAW_MAIN 31
#define LV_EVENT_DRAW_MAIN_END 32
#define LV_EVENT_DRAW_POST 34
#define LV_EVENT_DRAW_POST_END 35
#define LV_EVENT_COVER_CHECK 40
#define LV_EVENT_HIT_TEST 52
#define LV_EVENT_SIZE_CHANGED 18
#define LV_EVENT_STYLE_CHANGED 17
typedef void (*lv_event_cb_t)(lv_event_t *e);
typedef void (*lv_timer_cb_t)(lv_timer_t *t);
typedef uint32_t (*lv_tick_get_cb_t)(void);

#define LV_TEXT_ALIGN_AUTO 0
#define LV_TEXT_ALIGN_LEFT 1
#define LV_TEXT_ALIGN_CENTER 2
#define LV_TEXT_ALIGN_RIGHT 3
#define LV_LABEL_LONG_WRAP 0
#define LV_LABEL_LONG_DOT 1
#define LV_LABEL_LONG_SCROLL 2
#define LV_LABEL_LONG_SCROLL_CIRCULAR 3
#define LV_LABEL_LONG_CLIP 4
#define LV_LABEL_LONG_MODE_WRAP LV_LABEL_LONG_WRAP
#define LV_LABEL_LONG_MODE_DOTS LV_LABEL_LONG_DOT
#define LV_LABEL_LONG_MODE_SCROLL LV_LABEL_LONG_SCROLL
#define LV_LABEL_LONG_MODE_SCROLL_CIRCULAR LV_LABEL_LONG_SCROLL_CIRCULAR
#define LV_LABEL_LONG_MODE_CLIP LV_LABEL_LONG_CLIP
#define LV_LABEL_LONG_TXT_HINT (1 << 8)
#define LV_ALIGN_DEFAULT 0
#define LV_ALIGN_TOP_LEFT 1
#define LV_ALIGN_TOP_MID 2
#define LV_ALIGN_TOP_RIGHT 3
#define LV_ALIGN_BOTTOM_LEFT 4
#define LV_ALIGN_BOTTOM_MID 5
#define LV_ALIGN_BOTTOM_RIGHT 6
#define LV_ALIGN_LEFT_MID 7
#define LV_ALIGN_RIGHT_MID 8
#define LV_ALIGN_CENTER 9
#define LV_IMAGE_ALIGN_CONTAIN 0x02
#define LV_IMAGE_ALIGN_COVER 0x03

typedef enum {
    LV_STYLE_BG_COLOR = 1, LV_STYLE_BG_OPA, LV_STYLE_BG_MAIN_OPA, LV_STYLE_BG_GRAD_COLOR,
    LV_STYLE_BG_IMAGE_OPA, LV_STYLE_BG_IMAGE_RECOLOR_OPA,
    LV_STYLE_BORDER_COLOR, LV_STYLE_BORDER_OPA, LV_STYLE_BORDER_WIDTH, LV_STYLE_BORDER_SIDE,
    LV_STYLE_RADIUS, LV_STYLE_SHADOW_WIDTH, LV_STYLE_SHADOW_OPA, LV_STYLE_SHADOW_COLOR,
    LV_STYLE_OUTLINE_WIDTH, LV_STYLE_OUTLINE_OPA, LV_STYLE_OUTLINE_COLOR, LV_STYLE_OUTLINE_PAD,
    LV_STYLE_PAD_TOP, LV_STYLE_PAD_BOTTOM, LV_STYLE_PAD_LEFT, LV_STYLE_PAD_RIGHT,
    LV_STYLE_PAD_ROW, LV_STYLE_PAD_COLUMN, LV_STYLE_PAD_ALL,
    LV_STYLE_WIDTH, LV_STYLE_HEIGHT, LV_STYLE_MIN_WIDTH, LV_STYLE_MAX_WIDTH,
    LV_STYLE_MIN_HEIGHT, LV_STYLE_MAX_HEIGHT,
    LV_STYLE_TEXT_COLOR, LV_STYLE_TEXT_OPA, LV_STYLE_TEXT_FONT, LV_STYLE_TEXT_ALIGN,
    LV_STYLE_TEXT_LETTER_SPACE, LV_STYLE_TEXT_LINE_SPACE,
    LV_STYLE_LINE_WIDTH, LV_STYLE_LINE_OPA, LV_STYLE_LINE_COLOR, LV_STYLE_LINE_ROUNDED,
    LV_STYLE_ARC_WIDTH, LV_STYLE_ARC_OPA, LV_STYLE_ARC_COLOR, LV_STYLE_ARC_ROUNDED,
    LV_STYLE_OPA, LV_STYLE_OPA_LAYERED, LV_STYLE_BLEND_MODE, LV_STYLE_TRANSFORM_ANGLE,
    LV_STYLE_TRANSFORM_SCALE_X, LV_STYLE_TRANSFORM_SCALE_Y, LV_STYLE_TRANSFORM_PIVOT_X, LV_STYLE_TRANSFORM_PIVOT_Y,
    LV_STYLE_BG_IMAGE_SRC, LV_STYLE_BG_IMAGE_TILED, LV_STYLE_BG_MAIN_STOP, LV_STYLE_BG_GRAD_STOP,
    LV_STYLE_BORDER_POST, LV_STYLE_CLIP_CORNER, LV_STYLE_ANIM, LV_STYLE_ANIM_DURATION,
    LV_STYLE_ANIM_TIME, LV_STYLE_TRANSLATE_X, LV_STYLE_TRANSLATE_Y, LV_STYLE_LAYOUT,
    LV_STYLE_FLEX_FLOW, LV_STYLE_FLEX_GROW, LV_STYLE_FLEX_MAIN_PLACE, LV_STYLE_FLEX_CROSS_PLACE,
    LV_STYLE_GRID_COLUMN_DSC_ARRAY, LV_STYLE_GRID_ROW_DSC_ARRAY, LV_STYLE_GRID_COLUMN_ALIGN,
    LV_STYLE_GRID_ROW_ALIGN, LV_STYLE_IMAGE_OPA, LV_STYLE_IMAGE_RECOLOR, LV_STYLE_IMAGE_RECOLOR_OPA,
    LV_STYLE_SPACE_BEFORE, LV_STYLE_SPACE_AFTER, LV_STYLE_PAD_ROW_OLD, LV_STYLE_PAD_COLUMN_OLD,
    LV_STYLE_PAD_GAP,
} lv_style_prop_t;

extern const lv_font_t lv_font_montserrat_8;
extern const lv_font_t lv_font_montserrat_10;
extern const lv_font_t lv_font_montserrat_12;
extern const lv_font_t lv_font_montserrat_14;
extern const lv_font_t lv_font_montserrat_16;
extern const lv_font_t lv_font_montserrat_18;
extern const lv_font_t lv_font_montserrat_20;
extern const lv_font_t lv_font_montserrat_22;
extern const lv_font_t lv_font_montserrat_24;
extern const lv_font_t lv_font_montserrat_28;
extern const lv_font_t lv_font_montserrat_32;
extern const lv_font_t lv_font_montserrat_36;
extern const lv_font_t lv_font_montserrat_40;
extern const lv_font_t lv_font_montserrat_48;

typedef struct {
    uint32_t magic; uint32_t cf;
    int32_t w, h;
    uint32_t stride;
    uint32_t reserved_2;
    uint8_t pixel_size;
    uint8_t flags;
} lv_image_header_t;
typedef struct {
    lv_image_header_t header;
    uint32_t data_size;
    const uint8_t *data;
    const void *reserved;
    const void *reserved_2;
} lv_image_dsc_t;
typedef struct { uint32_t magic; const void *data; lv_image_header_t header; } lv_draw_buf_t;

/* LVGL API used by firmware/main/main.c */
lv_obj_t *lv_screen_active(void);
lv_obj_t *lv_layer_top(void);
lv_obj_t *lv_layer_sys(void);
lv_obj_t *lv_obj_create(lv_obj_t *parent);
lv_obj_t *lv_button_create(lv_obj_t *parent);
lv_obj_t *lv_label_create(lv_obj_t *parent);
lv_obj_t *lv_image_create(lv_obj_t *parent);
lv_obj_t *lv_slider_create(lv_obj_t *parent);
void lv_obj_delete(lv_obj_t *obj);
void lv_obj_clean(lv_obj_t *obj);
void lv_obj_set_pos(lv_obj_t *obj, int32_t x, int32_t y);
void lv_obj_set_x(lv_obj_t *obj, int32_t x);
void lv_obj_set_y(lv_obj_t *obj, int32_t y);
void lv_obj_set_size(lv_obj_t *obj, int32_t w, int32_t h);
void lv_obj_set_width(lv_obj_t *obj, int32_t w);
void lv_obj_set_height(lv_obj_t *obj, int32_t h);
int32_t lv_obj_get_x(lv_obj_t *obj);
int32_t lv_obj_get_y(lv_obj_t *obj);
int32_t lv_obj_get_width(lv_obj_t *obj);
int32_t lv_obj_get_height(lv_obj_t *obj);
int32_t lv_obj_get_x2(lv_obj_t *obj);
int32_t lv_obj_get_y2(lv_obj_t *obj);
void lv_obj_get_coords(const lv_obj_t *obj, lv_area_t *coords);
void lv_obj_get_click_area(const lv_obj_t *obj, lv_area_t *area);
void lv_obj_align(lv_obj_t *obj, int32_t align, int32_t x_ofs, int32_t y_ofs);
void lv_obj_center(lv_obj_t *obj);
void lv_obj_update_layout(lv_obj_t *obj);
bool lv_obj_is_valid(const lv_obj_t *obj);
uint32_t lv_obj_get_child_count(const lv_obj_t *obj);
lv_obj_t *lv_obj_get_child(const lv_obj_t *obj, int32_t idx);
lv_obj_t *lv_obj_get_parent(const lv_obj_t *obj);
lv_obj_t *lv_obj_get_screen(const lv_obj_t *obj);
void lv_obj_add_flag(lv_obj_t *obj, uint32_t f);
void lv_obj_remove_flag(lv_obj_t *obj, uint32_t f);
bool lv_obj_has_flag(const lv_obj_t *obj, uint32_t f);
void lv_obj_add_state(lv_obj_t *obj, uint32_t state);
void lv_obj_remove_state(lv_obj_t *obj, uint32_t state);
bool lv_obj_has_state(const lv_obj_t *obj, uint32_t state);
void lv_obj_set_user_data(lv_obj_t *obj, void *user_data);
void *lv_obj_get_user_data(const lv_obj_t *obj);
void lv_obj_move_foreground(lv_obj_t *obj);
void lv_obj_move_background(lv_obj_t *obj);
void lv_obj_remove_style_all(lv_obj_t *obj);
void lv_obj_set_style_bg_color(lv_obj_t *obj, lv_color_t value, uint32_t selector);
void lv_obj_set_style_bg_opa(lv_obj_t *obj, uint8_t value, uint32_t selector);
void lv_obj_set_style_bg_image_opa(lv_obj_t *obj, uint8_t value, uint32_t selector);
void lv_obj_set_style_bg_image_recolor_opa(lv_obj_t *obj, uint8_t value, uint32_t selector);
void lv_obj_set_style_bg_grad_color(lv_obj_t *obj, lv_color_t value, uint32_t selector);
void lv_obj_set_style_bg_main_opa(lv_obj_t *obj, uint8_t value, uint32_t selector);
void lv_obj_set_style_border_width(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_border_color(lv_obj_t *obj, lv_color_t value, uint32_t selector);
void lv_obj_set_style_border_opa(lv_obj_t *obj, uint8_t value, uint32_t selector);
void lv_obj_set_style_radius(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_shadow_width(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_shadow_opa(lv_obj_t *obj, uint8_t value, uint32_t selector);
void lv_obj_set_style_outline_width(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_outline_pad(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_pad_all(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_pad_top(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_pad_bottom(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_pad_left(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_pad_right(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_pad_row(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_pad_column(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_pad_gap(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_width(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_height(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_min_width(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_min_height(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_max_width(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_max_height(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_text_color(lv_obj_t *obj, lv_color_t value, uint32_t selector);
void lv_obj_set_style_text_opa(lv_obj_t *obj, uint8_t value, uint32_t selector);
void lv_obj_set_style_text_font(lv_obj_t *obj, const lv_font_t *value, uint32_t selector);
void lv_obj_set_style_text_align(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_text_letter_space(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_line_width(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_line_color(lv_obj_t *obj, lv_color_t value, uint32_t selector);
void lv_obj_set_style_line_opa(lv_obj_t *obj, uint8_t value, uint32_t selector);
void lv_obj_set_style_line_rounded(lv_obj_t *obj, bool value, uint32_t selector);
void lv_obj_set_style_arc_width(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_arc_color(lv_obj_t *obj, lv_color_t value, uint32_t selector);
void lv_obj_set_style_arc_opa(lv_obj_t *obj, uint8_t value, uint32_t selector);
void lv_obj_set_style_opa(lv_obj_t *obj, uint8_t value, uint32_t selector);
void lv_obj_set_style_bg_image_src(lv_obj_t *obj, const void *value, uint32_t selector);
void lv_obj_set_style_bg_image_tiled(lv_obj_t *obj, bool value, uint32_t selector);
void lv_obj_set_style_bg_main_stop(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_bg_grad_stop(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_clip_corner(lv_obj_t *obj, bool value, uint32_t selector);
void lv_obj_set_style_border_side(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_blend_mode(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_anim_duration(lv_obj_t *obj, uint32_t value, uint32_t selector);
void lv_obj_set_style_transform_width(lv_obj_t *obj, int32_t value, uint32_t selector);
void lv_obj_set_style_transform_height(lv_obj_t *obj, int32_t value, uint32_t selector);
uint32_t lv_obj_get_style_bg_opa(const lv_obj_t *obj, uint32_t part);
uint32_t lv_obj_get_style_opa(const lv_obj_t *obj, uint32_t part);
void lv_obj_set_flex_flow(lv_obj_t *obj, int32_t flow);
void lv_obj_set_flex_align(lv_obj_t *obj, int32_t main_place, int32_t cross_place, int32_t track_cross_place);
void lv_obj_set_style_flex_flow(lv_obj_t *obj, int32_t value, uint32_t selector);
int32_t lv_obj_get_scroll_y(lv_obj_t *obj);
int32_t lv_obj_get_scroll_top(lv_obj_t *obj);
int32_t lv_obj_get_scroll_bottom(lv_obj_t *obj);
void lv_obj_scroll_to_y(lv_obj_t *obj, int32_t y, int32_t anim);
void lv_obj_scroll_to_view_recursive(lv_obj_t *obj, int32_t anim);
void lv_obj_add_event_cb(lv_obj_t *obj, lv_event_cb_t cb, int32_t filter, void *user_data);
void lv_obj_remove_event_cb(lv_obj_t *obj, lv_event_cb_t cb);
void lv_obj_send_event(lv_obj_t *obj, int32_t code, void *param);
lv_obj_t *lv_indev_search_obj(lv_obj_t *obj, lv_point_t *point);
bool lv_obj_hit_test(lv_obj_t *obj, const lv_point_t *point);
int32_t lv_obj_get_ext_draw_size(const lv_obj_t *obj);
void lv_obj_invalidate(const lv_obj_t *obj);
void lv_obj_update_flag(lv_obj_t *obj, uint32_t f, bool v);
void lv_obj_set_ext_click_area(lv_obj_t *obj, int32_t size);
void lv_obj_set_scrollbar_mode(lv_obj_t *obj, int32_t mode);
void lv_obj_add_style(lv_obj_t *obj, const void *style, uint32_t selector);
void lv_obj_remove_style(lv_obj_t *obj, const void *style, uint32_t selector);
void lv_event_set_ext_draw_size(lv_event_t *e, int32_t size);
void *lv_event_get_user_data(lv_event_t *e);
lv_obj_t *lv_event_get_target(lv_event_t *e);
lv_obj_t *lv_event_get_current_target(lv_event_t *e);
lv_obj_t *lv_event_get_target_obj(lv_event_t *e);
void lv_draw_rect_dsc_init(void *dsc);
void lv_draw_line_dsc_init(void *dsc);
void lv_draw_arc_dsc_init(void *dsc);
void lv_draw_label_dsc_init(void *dsc);

/* label */
void lv_label_set_text(lv_obj_t *obj, const char *text);
void lv_label_set_text_fmt(lv_obj_t *obj, const char *fmt, ...);
void lv_label_set_long_mode(lv_obj_t *obj, int32_t mode);
void lv_label_set_text_static(lv_obj_t *obj, const char *text);
char *lv_label_get_text(const lv_obj_t *obj);
/* image */
void lv_image_set_src(lv_obj_t *obj, const void *src);
void lv_image_set_inner_align(lv_obj_t *obj, int32_t align);
void lv_image_set_scale(lv_obj_t *obj, uint32_t zoom);
void lv_image_set_pivot(lv_obj_t *obj, int32_t x, int32_t y);
void lv_image_set_offset_x(lv_obj_t *obj, int32_t x);
void lv_image_set_offset_y(lv_obj_t *obj, int32_t y);
void lv_image_cache_drop(const void *src);
void lv_image_set_antialias(lv_obj_t *obj, bool en);
void lv_image_set_rotation(lv_obj_t *obj, int32_t angle);
/* slider */
void lv_slider_set_value(lv_obj_t *obj, int32_t value, int32_t anim);
int32_t lv_slider_get_value(const lv_obj_t *obj);
void lv_slider_set_range(lv_obj_t *obj, int32_t min, int32_t max);
/* misc */
uint32_t lv_tick_get(void);
void lv_tick_inc(uint32_t ms);
void lv_tick_set_cb(lv_tick_get_cb_t cb);
lv_timer_t *lv_timer_create(lv_timer_cb_t cb, uint32_t period, void *user_data);
void lv_timer_delete(lv_timer_t *t);
void lv_timer_pause(lv_timer_t *t);
void lv_timer_resume(lv_timer_t *t);
void lv_timer_set_period(lv_timer_t *t, uint32_t period);
void lv_timer_ready(lv_timer_t *t);
void lv_refr_now(lv_display_t *disp);
void lv_display_set_default(lv_display_t *d);
lv_obj_t *lv_obj_get_group(const lv_obj_t *obj);
void lv_obj_add_state_edge(lv_obj_t *obj, uint32_t state);
lv_indev_t *lv_indev_active(void);
lv_display_t *lv_obj_get_display(const lv_obj_t *obj);
void lv_obj_redraw(lv_obj_t *obj, lv_layer_t *layer);


/* generic tolerant wrappers for LVGL calls that have no stand-in effect */
#define lv_obj_set_style_transform_width(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_remove_local_style_prop(o,p,s) ((void)(o),(void)(p),(void)(s))
#define lv_obj_set_style_pad_row(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_pad_column(o,v,s) ((void)(o),(void)(v),(void)(s))
lv_color_t lv_color_hex(uint32_t c);
static inline lv_color_t lv_color_hex_s(uint32_t c){ return lv_color_hex(c); }
#define lv_color_hex_s(c) lv_color_hex(c)
lv_event_code_t lv_event_get_code(lv_event_t *e);
lv_layer_t *lv_event_get_layer(lv_event_t *e);
void lv_obj_invalidate_area(const lv_obj_t *obj, const lv_area_t *area);
void lv_indev_set_long_press_time(lv_indev_t *indev, uint16_t time_ms);
void lv_indev_get_point(const lv_indev_t *indev, lv_point_t *point);
#define lv_obj_remove_style_all(o) ((void)(o))
#define lv_obj_set_style_all_noop(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_style_init(s) ((void)(s))
#define lv_style_reset(s) ((void)(s))
#define lv_style_set_bg_opa(s,v) ((void)(s),(void)(v))
#define lv_style_set_bg_color(s,v) ((void)(s),(void)(v))
#define lv_style_set_text_color(s,v) ((void)(s),(void)(v))
#define lv_style_set_radius(s,v) ((void)(s),(void)(v))
#define lv_style_set_text_font(s,v) ((void)(s),(void)(v))
#define lv_style_set_border_width(s,v) ((void)(s),(void)(v))
#define lv_style_set_border_color(s,v) ((void)(s),(void)(v))
#define lv_style_set_pad_all(s,v) ((void)(s),(void)(v))
#define lv_style_set_pad_row(s,v) ((void)(s),(void)(v))
#define lv_style_set_pad_column(s,v) ((void)(s),(void)(v))
#define lv_style_set_bg_main_stop(s,v) ((void)(s),(void)(v))
#define lv_style_set_bg_grad_color(s,v) ((void)(s),(void)(v))
#define lv_style_set_bg_grad_stop(s,v) ((void)(s),(void)(v))
#define lv_style_set_bg_image_src(s,v) ((void)(s),(void)(v))
#define lv_style_set_bg_image_tiled(s,v) ((void)(s),(void)(v))
#define lv_style_set_line_color(s,v) ((void)(s),(void)(v))
#define lv_style_set_line_width(s,v) ((void)(s),(void)(v))
#define lv_style_set_line_opa(s,v) ((void)(s),(void)(v))
#define lv_style_set_line_rounded(s,v) ((void)(s),(void)(v))
#define lv_style_set_arc_width(s,v) ((void)(s),(void)(v))
#define lv_style_set_arc_color(s,v) ((void)(s),(void)(v))
#define lv_style_set_arc_opa(s,v) ((void)(s),(void)(v))
#define lv_style_set_arc_rounded(s,v) ((void)(s),(void)(v))
#define lv_style_set_img_opa(s,v) ((void)(s),(void)(v))
#define lv_style_set_image_opa(s,v) ((void)(s),(void)(v))
#define lv_style_set_text_opa(s,v) ((void)(s),(void)(v))
#define lv_style_set_text_align(s,v) ((void)(s),(void)(v))
#define lv_style_set_text_letter_space(s,v) ((void)(s),(void)(v))
#define lv_style_set_bg_image_opa(s,v) ((void)(s),(void)(v))
#define lv_style_set_bg_image_recolor(s,v) ((void)(s),(void)(v))
#define lv_style_set_bg_image_recolor_opa(s,v) ((void)(s),(void)(v))
#define lv_style_set_bg_opa(s,v) ((void)(s),(void)(v))
#define lv_style_set_width(s,v) ((void)(s),(void)(v))
#define lv_style_set_height(s,v) ((void)(s),(void)(v))
#define lv_style_set_min_height(s,v) ((void)(s),(void)(v))
#define lv_style_set_max_height(s,v) ((void)(s),(void)(v))
#define lv_style_set_outline_width(s,v) ((void)(s),(void)(v))
#define lv_style_set_outline_pad(s,v) ((void)(s),(void)(v))
#define lv_style_set_outline_color(s,v) ((void)(s),(void)(v))
#define lv_style_set_outline_opa(s,v) ((void)(s),(void)(v))
#define lv_style_set_shadow_width(s,v) ((void)(s),(void)(v))
#define lv_style_set_shadow_opa(s,v) ((void)(s),(void)(v))
#define lv_style_set_opa(s,v) ((void)(s),(void)(v))
#define lv_style_set_pad_top(s,v) ((void)(s),(void)(v))
#define lv_style_set_pad_bottom(s,v) ((void)(s),(void)(v))
#define lv_style_set_pad_left(s,v) ((void)(s),(void)(v))
#define lv_style_set_pad_right(s,v) ((void)(s),(void)(v))
#define lv_style_set_anim_duration(s,v) ((void)(s),(void)(v))
#define lv_style_set_bg_grad(s,v) ((void)(s),(void)(v))
#define lv_style_set_bg_grad_dir(s,v) ((void)(s),(void)(v))
#define lv_style_set_border_side(s,v) ((void)(s),(void)(v))
#define lv_obj_set_style_pad_ver(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_pad_hor(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_max_width(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_min_width(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_min_height(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_max_height(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_bg_grad(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_bg_grad_dir(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_bg_image_recolor(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_bg_image_recolor_opa(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_arc_rounded(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_outline_color(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_outline_opa(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_shadow_color(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_shadow_offset_x(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_shadow_offset_y(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_pad_top(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_translate_x(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_translate_y(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_transform_angle(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_transform_scale(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_text_line_space(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_border_post(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_clip_corner(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_blend_mode(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_opa_layered(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_anim(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_layout(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_flex_flow(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_flex_grow(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_flex_main_place(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_flex_cross_place(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_flex_track_place(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_grid_column_dsc_array(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_grid_column_align(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_grid_row_dsc_array(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_grid_row_align(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_image_opa(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_image_recolor(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_image_recolor_opa(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_line_dash_width(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_line_dash_gap(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_line_rounded2(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_bg_grad_color2(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_bg_main_stop2(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_bg_grad_stop2(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_border_opa(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_bg_main_opa(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_bg_grad_color(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_pad_bottom(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_shadow_spread(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_image_align(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_image_antialias(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_obj_set_style_text_letter_space2(o,v,s) ((void)(o),(void)(v),(void)(s))
#define lv_draw_rect_dsc_init(e, d) ((void)(e),(void)(d))
void lv_draw_line_dsc_init(void *dsc);
#define lv_draw_arc_dsc_init(e, d) ((void)(e),(void)(d))
#define lv_draw_label_dsc_init(e, d) ((void)(e),(void)(d))
#define lv_obj_set_style_text_color_reset(o,s) ((void)(o),(void)(s))
#define lv_obj_set_style_bg_color_reset(o,s) ((void)(o),(void)(s))
#define lv_obj_set_style_bg_opa_reset(o,s) ((void)(o),(void)(s))
#define lv_obj_fade_out(o,t,d) ((void)(o),(void)(t),(void)(d))
#define lv_obj_fade_in(o,t,d) ((void)(o),(void)(t),(void)(d))

#endif
