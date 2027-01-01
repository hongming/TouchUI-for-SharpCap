/* TouchUI Finder — display preferences schema, defaults, validation and
 * binary encoding. Pure C (no ESP-IDF dependencies) so it can be unit tested
 * on the host as well as linked into the firmware.
 *
 * Persisted fields are display-only preferences. Temporary USB session data,
 * camera state, solve state and pairing secrets are never stored here.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define FINDER_PREFS_SCHEMA_VERSION 9u
#define FINDER_PREFS_BLOB_SIZE      20u

/* theme ids (schema v2+). Schema v0/v1 used the legacy ids 0=dark, 1=red,
 * 2=day, which are migrated on load: dark/day -> Day, red -> Night. Schema v3
 * migrated to 60% visibility defaults (schema v5). */
#define FINDER_PREFS_THEME_DAY        0u  /* dark UI, colour preview, 70% */
#define FINDER_PREFS_THEME_DUSK       1u  /* darker UI, colour preview, 20% */
#define FINDER_PREFS_THEME_NIGHT      2u  /* black/red UI, red preview, 5% */
#define FINDER_PREFS_THEME_DEEP_NIGHT 3u  /* pure black, deep red, min backlight */
#define FINDER_PREFS_THEME_MAX        FINDER_PREFS_THEME_DEEP_NIGHT

#define FINDER_PREFS_DEFAULT_THEME  FINDER_PREFS_THEME_DAY

/* recommended backlight per theme (percent). Hardware feedback 2026-12-24:
 * low defaults (5/15%) were invisible on the 4B panel, so all themes now
 * default to 60% and brightness stays manually adjustable. */
#define FINDER_PREFS_BRIGHTNESS_DAY        60u
#define FINDER_PREFS_BRIGHTNESS_DUSK       60u
#define FINDER_PREFS_BRIGHTNESS_NIGHT      60u
#define FINDER_PREFS_BRIGHTNESS_DEEP_NIGHT 60u

/* brightness: percent (10..100). Hardware check 2026-12-24: low LEDC duty
 * (5%, 15%) was invisible on the 4B panel; all theme defaults are 60% and
 * manual brightness range is 10..100%. Default matches FINDER_BRIGHTNESS_PERCENT. */
#define FINDER_PREFS_BRIGHTNESS_MIN     10u
#define FINDER_PREFS_BRIGHTNESS_MAX     100u
#define FINDER_PREFS_DEFAULT_BRIGHTNESS 60u

/* screen timeout: 0 = never dim/sleep (current behaviour); otherwise seconds */
#define FINDER_PREFS_TIMEOUT_DISABLED 0u
#define FINDER_PREFS_TIMEOUT_MIN_ACTIVE 15u
#define FINDER_PREFS_TIMEOUT_MAX 3600u
#define FINDER_PREFS_DEFAULT_TIMEOUT FINDER_PREFS_TIMEOUT_DISABLED

/* reticle (schema v8+, Phase 07R Angular Reticle): 0 off, 1 crosshair
 * (default), 2 Telrad 0.5/2/4 deg rings, 3 Precision 0.25/0.5/1 deg rings.
 * Schema v0..v5 had no reticle UI -> default Crosshair.  Schema v6/v7 used
 * 0 off, 1 open crosshair, 2 crosshair, 3 fixed-pixel center circle; on
 * migration 0 stays off and 1/2/3 map to Crosshair (the old fixed-pixel
 * circle cannot be represented as an angular mode). */
#define FINDER_PREFS_RETICLE_OFF        0u
#define FINDER_PREFS_RETICLE_CROSSHAIR  1u
#define FINDER_PREFS_RETICLE_TELRAD     2u
#define FINDER_PREFS_RETICLE_PRECISION  3u
#define FINDER_PREFS_RETICLE_MAX        FINDER_PREFS_RETICLE_PRECISION
#define FINDER_PREFS_DEFAULT_RETICLE    FINDER_PREFS_RETICLE_CROSSHAIR

/* overlay density (schema v6 naming): 0 Minimal (3), 1 Normal (8, default),
 * 2 Explore (32).  The stored byte values stay compatible with v1..v5. */
#define FINDER_PREFS_DENSITY_MINIMAL 0u
#define FINDER_PREFS_DENSITY_NORMAL  1u
#define FINDER_PREFS_DENSITY_EXPLORE 2u
#define FINDER_PREFS_DENSITY_MAX     FINDER_PREFS_DENSITY_EXPLORE
#define FINDER_PREFS_DEFAULT_DENSITY FINDER_PREFS_DENSITY_NORMAL
#define FINDER_PREFS_DENSITY_SPARSE  FINDER_PREFS_DENSITY_MINIMAL
#define FINDER_PREFS_DENSITY_DENSE   FINDER_PREFS_DENSITY_EXPLORE

/* Display orientation (schema v7+): pure ESP32 display transform, never
 * changes SharpCap's original image.  rotation is 0/1/2/3 for 0/90/180/270
 * degrees clockwise; flip_h/flip_v are applied in source image space before
 * the clockwise rotation (0/1 booleans). */
#define FINDER_PREFS_ROTATION_0    0u
#define FINDER_PREFS_ROTATION_90   1u
#define FINDER_PREFS_ROTATION_180  2u
#define FINDER_PREFS_ROTATION_270  3u
#define FINDER_PREFS_ROTATION_MAX  FINDER_PREFS_ROTATION_270
#define FINDER_PREFS_DEFAULT_ROTATION FINDER_PREFS_ROTATION_0

/* Solve Assist remembered preference (schema v9+, Phase 09): index into
 * 500/1000/2000/3000/5000 ms presets; default 2 s.  This is a user
 * preference only, never an original camera exposure or device state. */
#define FINDER_PREFS_ASSIST_PRESET_0_5S 0u
#define FINDER_PREFS_ASSIST_PRESET_1S   1u
#define FINDER_PREFS_ASSIST_PRESET_2S   2u
#define FINDER_PREFS_ASSIST_PRESET_3S   3u
#define FINDER_PREFS_ASSIST_PRESET_5S   4u
#define FINDER_PREFS_ASSIST_PRESET_MAX  FINDER_PREFS_ASSIST_PRESET_5S
#define FINDER_PREFS_DEFAULT_ASSIST_PRESET FINDER_PREFS_ASSIST_PRESET_2S

typedef struct {
    uint8_t schema_version;
    uint8_t theme;
    uint8_t brightness;
    uint16_t screen_timeout_s;
    uint8_t reticle_mode;
    uint8_t overlay_density;
    uint8_t view_rotation;
    uint8_t view_flip_h;
    uint8_t view_flip_v;
    uint8_t solve_assist_preset;
} finder_prefs_t;

/* Fill *out with safe defaults matching the existing display behaviour. */
void finder_prefs_defaults(finder_prefs_t *out);

/* Recommended default brightness for a theme id (falls back to Day). */
uint8_t finder_prefs_theme_brightness(uint8_t theme);

/* Solve Assist preset index -> milliseconds (safe fallback 2000 ms). */
uint16_t finder_prefs_assist_exposure_ms(uint8_t preset_index);

/* Validate/clamp fields. Older schema versions are migrated in place; a
 * schema newer than this firmware is rejected (returns false). Returns true
 * when the struct is usable and sets *changed if any field was altered. */
bool finder_prefs_sanitize(finder_prefs_t *p, bool *changed);

/* Decode a persisted blob. On any corruption, truncation, version mismatch
 * or CRC failure, *out is set to defaults and false is returned. */
bool finder_prefs_unpack(const uint8_t *blob, size_t len, finder_prefs_t *out);

/* Encode into a 20-byte blob (sanitised copy), including magic, schema
 * version and CRC32. Returns the number of bytes written. */
size_t finder_prefs_pack(const finder_prefs_t *p, uint8_t out[FINDER_PREFS_BLOB_SIZE]);

bool finder_prefs_equal(const finder_prefs_t *a, const finder_prefs_t *b);
