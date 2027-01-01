/* TouchUI Finder — firmware configuration and product identity.
 *
 * Single place for compile-time defaults and tunables used by the ESP32-P4
 * application.  Board/silicon settings stay in sdkconfig.defaults; the few
 * user-visible build options live in main/Kconfig.projbuild.
 *
 * Nothing here is secret: pairing keys live only in NVS and are never
 * compiled in or logged.
 */
#pragma once

#include <stddef.h>
#include "sdkconfig.h"
#include "finder_gain.h"

/* ---- product identity ---------------------------------------------------- */

#define FINDER_PERF_DIAG_ENABLED CONFIG_TOUCHUI_FINDER_PERF_DIAG
#define FINDER_PRODUCT_NAME      "TouchUI Finder"
#define FINDER_FIRMWARE_VERSION  "0.2.0-finder.alpha.1"
/* Sent as the link HELLO "fw" field; keep short (<= 24 bytes). */
#define FINDER_FIRMWARE_ID       "touchui-p4-0.2"

/* Phase 15B: STOP write path is closed unless this explicit simulation
 * Kconfig switch is enabled.  Default build has no STOP UI/task/request. */
#ifdef CONFIG_TOUCHUI_FINDER_SIM_STOP
#define FINDER_SIM_STOP_ENABLED 1
#else
#define FINDER_SIM_STOP_ENABLED 0
#endif
/* SIM-only top-right STOP control (Phase 15R1 trial 180x80).  Screen-
 * coordinate rectangle x=[510,690), y=[2,82); the default build never shows
 * or adds it and keeps all geometry below unchanged.  In the SIM build the
 * whole page below the block is shifted down by FINDER_STOP_SHIFT_Y (84):
 * the dock container (status strip + preview + dock rows) starts at y=84,
 * EXP/GAIN sit inside that strip (screen y 91..129), the preview is
 * y 136..720 and the +/- zoom buttons shift down by FINDER_STOP_ZOOM_DY (32)
 * inside the preview (screen y 178..234 and 244..300), wholly below the STOP
 * block instead of under it.  Immersive hides the strip and fills y 84..720.
 * See finder_config.h FINDER_STOP_SHIFT_Y / FINDER_STOP_ZOOM_DY below. */
#define FINDER_STOP_BTN_X        510
#define FINDER_STOP_BTN_Y        2
#define FINDER_STOP_BTN_W        180
#define FINDER_STOP_BTN_H        80
#define FINDER_STOP_TASK_STACK_BYTES 4096

/* ---- Phase 15R1 SIM-only layout around the 180x80 STOP block ----------- */
/* Default build: none of the SIM geometry is used and all original macros
 * above (STATUS_H 52, PREVIEW_H 540, DOCK_Y 592, zoom 10/76) stay intact. */
#if FINDER_SIM_STOP_ENABLED
/* The page below the STOP block (status strip, preview, dock rows) is the
 * dock container at y=84..720; the +/- zoom buttons are preview children
 * that shift down by FINDER_STOP_ZOOM_DY (32) inside the preview so they
 * sit below the STOP block: + at screen y 178..234, - at 244..300.  The
 * status strip is y 84..136 (EXP/GAIN screen y 91..129) and the normal
 * preview is y 136..720.  Immersive hides the strip and fills y 84..720. */
#define FINDER_STOP_SHIFT_Y      84
#define FINDER_STOP_ZOOM_DY      (FINDER_STOP_SHIFT_Y - STATUS_H)   /* 32 */
#define STOP_SCAN_STACK_BYTES    3072
#define STOP_SCAN_PRIO           4
#else
#define FINDER_STOP_SHIFT_Y      0
#define FINDER_STOP_ZOOM_DY      0
#endif

/* ---- display / layout (720x720 ST7703 MIPI-DSI panel) -------------------- */

#define SCREEN_W                 720
#define SCREEN_H                 720
#define STATUS_H                 52
#define PREVIEW_H                540   /* 720x540 = 4:3 full image area */
#define DOCK_Y                   (STATUS_H + PREVIEW_H)   /* 592 */
#define FINDER_BRIGHTNESS_PERCENT 60

/* Phase 03 Finder layout */
#define FINDER_MAIN_BTN_Y        4       /* relative to dock */
#define FINDER_MAIN_BTN_H        84
#define FINDER_FEEDBACK_Y        94      /* relative to dock */
#define FINDER_STATUS_BTN_Y      7
#define FINDER_STATUS_BTN_H      38
#define FINDER_EXP_BTN_X         138
#define FINDER_EXP_BTN_W         146
#define FINDER_GAIN_BTN_X        292
#define FINDER_GAIN_BTN_W        142
#define FINDER_SOLVE_TEXT_X      445
#define FINDER_DRAG_THRESHOLD_PX 12
#define FINDER_TAP_MAX_MOVE_PX   20

/* ---- Phase 02: night mode / backlight / screen-off ---------------------- */
#define FINDER_RED_GAIN_NIGHT      100u  /* full red-channel range */
#define FINDER_RED_GAIN_DEEP_NIGHT 70u   /* further dimmed red preview */
#define FINDER_BOOT_BACKLIGHT_TIMEOUT_MS 1500
#define FINDER_LONG_PRESS_MS       1000
#define FINDER_LONG_PRESS_MOVE_PX  30
#define FINDER_BRIGHTNESS_STEP     5
#define FINDER_BRIGHTNESS_MIN      10
#define FINDER_BRIGHTNESS_MAX      100
#define FINDER_AUTOOFF_TIMEOUTS_S  {0, 15, 30, 60}
#define FINDER_AUTOOFF_OPTION_COUNT 4
#define FINDER_BRIGHT_SLIDER_Y     198

/* Zoom buttons drawn over the top-right corner of the preview. */
#define FINDER_ZOOM_BTN_SIZE     56
#define FINDER_ZOOM_BTN_X        (SCREEN_W - 66)
#define FINDER_ZOOM_BTN_IN_Y     10
#define FINDER_ZOOM_BTN_OUT_Y    76
#define FINDER_ZOOM_GUARD_X      (SCREEN_W - 72)           /* button hit exclusion */
#define FINDER_ZOOM_GUARD_Y      (STATUS_H + 142)

/* ---- limits / presets ---------------------------------------------------- */

#define MAX_PRESETS              10
#define MAX_TARGETS              32
#define RETICLE_THICKNESS        2      /* thin reticle lines */
#define RETICLE_CROSS_GAP        6      /* Crosshair: small empty centre gap */
#define RETICLE_CROSS_ARM        36
#define RETICLE_CENTER_GAP       8      /* minimal center marker under rings */
#define RETICLE_CENTER_ARM       22
#define OVERLAY_MARKER_SIZE      FINDER_OVERLAY_MARKER_SIZE
#define OVERLAY_MARKER_BORDER    1
#define FINDER_MAG_MIN           6.0f
#define FINDER_MAG_MAX           12.0f
#define FINDER_MAG_DEFAULT       9.0f
#define FINDER_EXP_PRESETS       {1.0f, 10.0f, 50.0f, 100.0f, 200.0f, 500.0f, 1000.0f, 2000.0f, 3000.0f, 5000.0f}
/* MAX_GAIN_PRESETS / FINDER_GAIN_PRESETS live in finder_gain.h. */

/* ---- USB link / NVS (wire-compatible with bridge/usb_link.py) ------------ */

#define FINDER_NVS_LINK_NS       "touchui"
#define FINDER_NVS_KEY_DEVICE_ID "device_id"
#define FINDER_NVS_KEY_SECRET    "secret"
/* Reserved for Phase 02 display preferences; never holds pairing data. */
#define FINDER_NVS_PREFS_NS      "finder_prefs"
#define FINDER_PREFS_NVS_KEY      "prefs"
/* Phase 12B: non-sensitive last-used camera preference, stored separately
 * from pairing secrets and from the display-prefs blob/schema. */
#define FINDER_CAMERA_PREF_NVS_KEY "camera"
#define FINDER_PREFS_DEBOUNCE_MS  800
#define FINDER_PREFS_SAVE_RETRY_MS 5000
#define FINDER_PREFS_INIT_SAVE_DELAY_MS 2000

/* ---- live preview (Gateway live_preview limits: edge 640/960/1280, q 50..85) */

#define PREVIEW_MAX_EDGE         CONFIG_TOUCHUI_FINDER_PREVIEW_MAX_EDGE
#define PREVIEW_BUF_BYTES        ((size_t)PREVIEW_MAX_EDGE * PREVIEW_MAX_EDGE * 2)
#define JPEG_BUF_MAX             (420 * 1024)
#ifdef CONFIG_TOUCHUI_FINDER_JPEG_HW_DECODE
#define FINDER_JPEG_HW_DECODE_ENABLED 1
#else
#define FINDER_JPEG_HW_DECODE_ENABLED 0
#endif
#define PREVIEW_MAX_FRAMES       600
#define PREVIEW_MAX_SECONDS      120
#define PREVIEW_JPEG_QUALITY     CONFIG_TOUCHUI_FINDER_PREVIEW_JPEG_QUALITY
#define PREVIEW_MIN_GAP_MS       200
#define PREVIEW_START_TIMEOUT_MS 8000
#define PREVIEW_FRAME_TIMEOUT_MS 3000
#define PREVIEW_STOP_TIMEOUT_MS  3000
#define PREVIEW_SESSION_RETRY_MS 1500
#define PREVIEW_FRAME_RETRY_MS   300
#define PREVIEW_FRAME_RETRY_MAX_MS 2400
#define PREVIEW_SESSION_RETRY_MAX_MS 5000
#define PREVIEW_RENEW_DELAY_MS   600
#define PREVIEW_PAUSED_MS        400

/* ---- worker pacing and Gateway command timeouts -------------------------- */

#define UI_TICK_MS               40
#define CMD_QUEUE_WAIT_MS        40
#define CAMERA_REFRESH_MS        4000
#define SOLVE_POLL_MS            700
#define OVERLAY_REFRESH_MS       1500
#define VALIDITY_POLL_MS         3000   /* solve validity refresh when idle */
/* Phase 14R5 (R12): board-side bounds matching host DEFAULT_TTL_SECONDS=90.
 * Host-grace expires a FRESH display if validity queries stop succeeding. */
#define FINDER_VALIDITY_TTL_MS   90000
#define FINDER_VALIDITY_HOST_GRACE_MS 15000
#define CAMERA_TIMEOUT_MS        4000
#define CAMERA_SET_TIMEOUT_MS    6000
/* Phase 12B: camera list / explicit selection / hardware startup linkage. */
#define CAMERA_LIST_TIMEOUT_MS   8000
#define CAMERA_SELECT_TIMEOUT_MS 52000   /* > Gateway 45 s + relay 50 s */
#define CAMERA_LIST_REFRESH_MS   15000
#define CAMERA_READY_POLL_MS     500
#define CAMERA_READY_TIMEOUT_MS  15000   /* wait camera.get confirms target */
#define CAMERA_RECONCILE_MS      1500
#define CAMERA_RECONCILE_MAX     3
#define CAMERA_PREVIEW_HOLD_WAIT_MS 9000
#define CAMERA_FRAME_WAIT_MS     15000   /* first new frame after selection */
#define CAMERA_FRAME_POLL_MS     100
#define FINDER_PREVIEW_OWNER     "touchui-finder"
#define MOUNT_STATUS_TIMEOUT_MS  3000
#define MOUNT_STATUS_POLL_MS     4000
#define MOUNT_STATUS_STARTUP_POLL_MS 1000
#define FINDER_CAMERA_PHASE_NOTE_MS 4000
#define SOLVE_STATUS_TIMEOUT_MS  4000
#define SOLVE_START_TIMEOUT_MS   12000
#define OVERLAY_TIMEOUT_MS       4000
#define OPTICS_REFRESH_MS        3000
#define OPTICS_TIMEOUT_MS        5000

/* ---- Phase 06: optical equipment profiles / alignment calibration ------- */
#define FINDER_OPTICS_MAX_PROFILES 16
#define FINDER_OPTICS_ID_MAX        48
#define FINDER_OPTICS_NAME_MAX      64
#define FINDER_OPTICS_CAMERA_MAX    96
#define FINDER_OPTICS_REASON_MAX    48
#define FINDER_OPTICS_MESSAGE_MAX   96
#define FINDER_OPTICS_GEOM_KEY_MAX  48
#define FINDER_OPTICS_COORD_MAX     32
#define FINDER_OPTICS_CELL_MAX      32
#define FINDER_CAL_CANDIDATE_DIAM    56
#define FINDER_CAL_CANDIDATE_GAP     12
#define FINDER_CAL_CANDIDATE_ARM     26

/* ---- Phase 07R: fixed angular reticle (Telrad-like rings) ---------------- */
#define FINDER_RETICLE_BTN_X         8
#define FINDER_RETICLE_BTN_Y         8
#define FINDER_RETICLE_BTN_W         128
#define FINDER_RETICLE_BTN_H         44
#define FINDER_RETICLE_HINT_W        300
#define FINDER_RETICLE_HINT_H        24
#define FINDER_RETICLE_FEEDBACK_MS   1500
#define FINDER_RETICLE_RING_POINTS   128
#define FINDER_RETICLE_MAX_SEGMENTS  (FINDER_RETICLE_RING_POINTS * 3)

/* ---- Phase 08: target lock / angular offset (read-only session state) ---- */
#define FINDER_LOCK_RESOLVE_TIMEOUT_MS 5000
#define FINDER_LOCK_CHIP_X            8
#define FINDER_LOCK_CHIP_MARGIN       8
#define FINDER_LOCK_CHIP_H            36
#define FINDER_LOCK_LABEL_CHAR_W      9
#define FINDER_LOCK_LABEL_H           20

/* ---- Phase 09: Solve Assist (temporary exposure solve/restore) ---------- */
#define FINDER_ASSIST_LONG_PRESS_MS   800
#define FINDER_ASSIST_POLL_MS         300
#define FINDER_ASSIST_TIMEOUT_MS      5000
#define FINDER_ASSIST_PRESET_COUNT    5

/* ---- Phase 11: host diagnostics / System Status -------------------------- */
#define FINDER_DIAG_POLL_MS           5000   /* normal low-frequency refresh */
#define FINDER_DIAG_POLL_DEGRADED_MS  1500   /* fault/recovery or System Status open */
#define FINDER_DIAG_TIMEOUT_MS        2000

/* ---- touch gestures ------------------------------------------------------ */

#define FINDER_ZOOM_MIN              1.0f
#define FINDER_ZOOM_MAX              4.0f
#define FINDER_ZOOM_STEP             1.25f
#define FINDER_DOUBLE_TAP_ZOOM       2.0f
#define FINDER_DOUBLE_TAP_GAP_MS     350
#define FINDER_DOUBLE_TAP_DIST_PX    60
#define FINDER_DOUBLE_TAP_MAX_MOVE_PX 30
#define FINDER_TAP_MAX_MS            600
#define FINDER_PINCH_END_GUARD_MS    300
