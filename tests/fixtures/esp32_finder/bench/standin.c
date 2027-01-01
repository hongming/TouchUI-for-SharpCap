/* 15R4A-4 host-only harness for the real firmware/main/main.c UI.
 *
 * Compiles the UNMODIFIED firmware main.c against a header-level LVGL
 * stand-in (harness/lvgl.h + this file): an object tree with geometry,
 * hierarchy, visibility, clickable flags, style opacity/background colour,
 * screen-space coordinates and LVGL's z-order.  It is NOT LVGL and does NOT
 * render pixels; the firmware's own build_ui(), stop_layout_apply_now(),
 * build_finder_view_from_snap(), preview_point_allowed(), update_ui tick and
 * calibration_pick_screen() run as written.
 *
 * The harness runs "uptime" (esp_timer / lv_tick) with a virtual clock that
 * advances only when the harness says so, so touch taps and ticks are
 * deterministic.  Touch samples come from the harness script.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdbool.h>
#include <math.h>

#ifdef P15_MAIN_UNDER_TEST
/* ====================== compile the real firmware main.c ================== */
#include "main.c"
#endif
