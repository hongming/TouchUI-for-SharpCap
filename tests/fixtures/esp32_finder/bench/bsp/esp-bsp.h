/* 15R4A-4 host-only BSP shim: records brightness/touch input for the harness. */
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include "lvgl.h"
bool bsp_display_lock(uint32_t timeout_ms);
void bsp_display_unlock(void);
int bsp_display_brightness_set(int brightness_percent);
void *bsp_display_start(void);
int bsp_touch_raw_count(void);
bool bsp_touch_raw_point(int idx, int *x, int *y);
lv_indev_t *bsp_display_get_input_dev(void);
void *bsp_display_get_display(void);
/* Phase 15R4A-5: field names match the product BSP (SIM-only) struct so
 * main.c's read-error delta and heartbeat use the product names. */
typedef struct { uint32_t samples; uint32_t read_errors; uint32_t press_edges; uint32_t release_edges; uint32_t max_points; } bsp_touch_diag_t;
void bsp_touch_diag_snapshot(bsp_touch_diag_t *out);
void p15_touch_diag_count(uint32_t samples, uint32_t read_errors, uint32_t press_edges, uint32_t release_edges, uint32_t max_points);
