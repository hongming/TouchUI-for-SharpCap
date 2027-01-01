#include "finder_prefs_core.h"

#include <string.h>

static const uint8_t PREFS_MAGIC[4] = {'F', 'P', 'R', 'F'};

static uint32_t crc32_ieee(const uint8_t *data, size_t len)
{
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int b = 0; b < 8; b++) {
            crc = (crc >> 1) ^ (0xEDB88320u & (uint32_t)(-(int32_t)(crc & 1u)));
        }
    }
    return ~crc;
}

uint8_t finder_prefs_theme_brightness(uint8_t theme)
{
    switch (theme) {
    case FINDER_PREFS_THEME_DUSK:
        return FINDER_PREFS_BRIGHTNESS_DUSK;
    case FINDER_PREFS_THEME_NIGHT:
        return FINDER_PREFS_BRIGHTNESS_NIGHT;
    case FINDER_PREFS_THEME_DEEP_NIGHT:
        return FINDER_PREFS_BRIGHTNESS_DEEP_NIGHT;
    case FINDER_PREFS_THEME_DAY:
    default:
        return FINDER_PREFS_BRIGHTNESS_DAY;
    }
}

uint16_t finder_prefs_assist_exposure_ms(uint8_t preset_index)
{
    switch (preset_index) {
    case FINDER_PREFS_ASSIST_PRESET_0_5S: return 500u;
    case FINDER_PREFS_ASSIST_PRESET_1S:   return 1000u;
    case FINDER_PREFS_ASSIST_PRESET_2S:   return 2000u;
    case FINDER_PREFS_ASSIST_PRESET_3S:   return 3000u;
    case FINDER_PREFS_ASSIST_PRESET_5S:   return 5000u;
    default: return 2000u;
    }
}

void finder_prefs_defaults(finder_prefs_t *out)
{
    if (out == NULL) {
        return;
    }
    out->schema_version = FINDER_PREFS_SCHEMA_VERSION;
    out->theme = FINDER_PREFS_DEFAULT_THEME;
    out->brightness = FINDER_PREFS_DEFAULT_BRIGHTNESS;
    out->screen_timeout_s = FINDER_PREFS_DEFAULT_TIMEOUT;
    out->reticle_mode = FINDER_PREFS_DEFAULT_RETICLE;
    out->overlay_density = FINDER_PREFS_DEFAULT_DENSITY;
    out->view_rotation = FINDER_PREFS_DEFAULT_ROTATION;
    out->view_flip_h = 0u;
    out->view_flip_v = 0u;
    out->solve_assist_preset = FINDER_PREFS_DEFAULT_ASSIST_PRESET;
}

bool finder_prefs_sanitize(finder_prefs_t *p, bool *changed)
{
    if (p == NULL) {
        return false;
    }
    bool c = false;
    if (p->schema_version > FINDER_PREFS_SCHEMA_VERSION) {
        return false;
    }
    if (p->schema_version < FINDER_PREFS_SCHEMA_VERSION) {
        uint8_t from = p->schema_version;
        /* Schema v0/v1 used legacy theme ids 0=dark, 1=red, 2=day; map them to
         * current ids. Schema < 5 refreshes brightness to the 60% visibility
         * default (lower calibration defaults were invisible on hardware);
         * other fields such as timeout/reticle/density are validated below. */
        if (from <= 1u) {
            p->theme = (p->theme == 1u) ? FINDER_PREFS_THEME_NIGHT
                                        : FINDER_PREFS_THEME_DAY;
        }
        if (p->theme > FINDER_PREFS_THEME_MAX) {
            p->theme = FINDER_PREFS_DEFAULT_THEME;
        }
        if (from < 5u) {
            /* v0..v4 calibration defaults were refreshed to 60% in v5. */
            p->brightness = finder_prefs_theme_brightness(p->theme);
        }
        if (from < 6u) {
            /* v0..v5 had no reticle UI; adopt the Crosshair default. */
            p->reticle_mode = FINDER_PREFS_DEFAULT_RETICLE;
        } else if (from < 8u) {
            /* Phase 04..07 modes -> Phase 07R: preserve Off and Crosshair
             * behaviour; old fixed-pixel circle/open-cross map to Crosshair. */
            if (p->reticle_mode == 0u) {
                p->reticle_mode = FINDER_PREFS_RETICLE_OFF;
            } else {
                p->reticle_mode = FINDER_PREFS_RETICLE_CROSSHAIR;
            }
        }
        if (from < 7u) {
            /* v0..v6 had no display orientation controls. */
            p->view_rotation = FINDER_PREFS_DEFAULT_ROTATION;
            p->view_flip_h = 0u;
            p->view_flip_v = 0u;
        }
        if (from < 9u) {
            /* v0..v8 had no remembered Solve Assist exposure preference. */
            p->solve_assist_preset = FINDER_PREFS_DEFAULT_ASSIST_PRESET;
        }
        p->schema_version = FINDER_PREFS_SCHEMA_VERSION;
        c = true;
    }
    if (p->theme > FINDER_PREFS_THEME_MAX) {
        p->theme = FINDER_PREFS_DEFAULT_THEME;
        c = true;
    }
    if (p->brightness < FINDER_PREFS_BRIGHTNESS_MIN) {
        p->brightness = FINDER_PREFS_BRIGHTNESS_MIN;
        c = true;
    } else if (p->brightness > FINDER_PREFS_BRIGHTNESS_MAX) {
        p->brightness = FINDER_PREFS_BRIGHTNESS_MAX;
        c = true;
    }
    if (p->reticle_mode > FINDER_PREFS_RETICLE_MAX) {
        p->reticle_mode = FINDER_PREFS_DEFAULT_RETICLE;
        c = true;
    }
    if (p->overlay_density > FINDER_PREFS_DENSITY_MAX) {
        p->overlay_density = FINDER_PREFS_DEFAULT_DENSITY;
        c = true;
    }
    if (p->view_rotation > FINDER_PREFS_ROTATION_MAX) {
        p->view_rotation = FINDER_PREFS_DEFAULT_ROTATION;
        c = true;
    }
    if (p->view_flip_h > 1u) {
        p->view_flip_h = p->view_flip_h != 0u ? 1u : 0u;
        c = true;
    }
    if (p->view_flip_v > 1u) {
        p->view_flip_v = p->view_flip_v != 0u ? 1u : 0u;
        c = true;
    }
    if (p->solve_assist_preset > FINDER_PREFS_ASSIST_PRESET_MAX) {
        p->solve_assist_preset = FINDER_PREFS_DEFAULT_ASSIST_PRESET;
        c = true;
    }
    if (p->screen_timeout_s != FINDER_PREFS_TIMEOUT_DISABLED) {
        if (p->screen_timeout_s < FINDER_PREFS_TIMEOUT_MIN_ACTIVE) {
            p->screen_timeout_s = FINDER_PREFS_TIMEOUT_MIN_ACTIVE;
            c = true;
        } else if (p->screen_timeout_s > FINDER_PREFS_TIMEOUT_MAX) {
            p->screen_timeout_s = FINDER_PREFS_TIMEOUT_MAX;
            c = true;
        }
    }
    if (changed != NULL) {
        *changed = c;
    }
    return true;
}

bool finder_prefs_unpack(const uint8_t *blob, size_t len, finder_prefs_t *out)
{
    if (out == NULL) {
        return false;
    }
    if (blob == NULL || len != FINDER_PREFS_BLOB_SIZE ||
        memcmp(blob, PREFS_MAGIC, sizeof(PREFS_MAGIC)) != 0) {
        finder_prefs_defaults(out);
        return false;
    }
    uint32_t stored_crc = (uint32_t)blob[16] | ((uint32_t)blob[17] << 8) |
                          ((uint32_t)blob[18] << 16) | ((uint32_t)blob[19] << 24);
    if (stored_crc != crc32_ieee(blob, 16)) {
        finder_prefs_defaults(out);
        return false;
    }
    if (blob[4] > FINDER_PREFS_SCHEMA_VERSION) {
        finder_prefs_defaults(out);
        return false;
    }
    finder_prefs_t p;
    p.schema_version = blob[4];
    p.theme = blob[6];
    p.brightness = blob[7];
    p.reticle_mode = blob[8];
    p.overlay_density = blob[9];
    p.screen_timeout_s = (uint16_t)(blob[10] | ((uint16_t)blob[11] << 8));
    p.view_rotation = blob[12];
    p.view_flip_h = blob[13];
    p.view_flip_v = blob[14];
    p.solve_assist_preset = blob[5];
    if (!finder_prefs_sanitize(&p, NULL)) {
        finder_prefs_defaults(out);
        return false;
    }
    *out = p;
    return true;
}

size_t finder_prefs_pack(const finder_prefs_t *p, uint8_t out[FINDER_PREFS_BLOB_SIZE])
{
    finder_prefs_t v;
    if (p == NULL) {
        finder_prefs_defaults(&v);
    } else {
        v = *p;
        if (!finder_prefs_sanitize(&v, NULL)) {
            finder_prefs_defaults(&v);
        }
    }
    memset(out, 0, FINDER_PREFS_BLOB_SIZE);
    memcpy(out, PREFS_MAGIC, sizeof(PREFS_MAGIC));
    out[4] = v.schema_version;
    out[6] = v.theme;
    out[7] = v.brightness;
    out[8] = v.reticle_mode;
    out[9] = v.overlay_density;
    out[10] = (uint8_t)(v.screen_timeout_s & 0xFFu);
    out[11] = (uint8_t)((v.screen_timeout_s >> 8) & 0xFFu);
    out[12] = v.view_rotation;
    out[5] = v.solve_assist_preset;
    out[13] = v.view_flip_h;
    out[14] = v.view_flip_v;
    uint32_t crc = crc32_ieee(out, 16);
    out[16] = (uint8_t)(crc & 0xFFu);
    out[17] = (uint8_t)((crc >> 8) & 0xFFu);
    out[18] = (uint8_t)((crc >> 16) & 0xFFu);
    out[19] = (uint8_t)((crc >> 24) & 0xFFu);
    return FINDER_PREFS_BLOB_SIZE;
}

bool finder_prefs_equal(const finder_prefs_t *a, const finder_prefs_t *b)
{
    if (a == NULL || b == NULL) {
        return a == b;
    }
    return a->schema_version == b->schema_version &&
           a->theme == b->theme &&
           a->brightness == b->brightness &&
           a->screen_timeout_s == b->screen_timeout_s &&
           a->reticle_mode == b->reticle_mode &&
           a->overlay_density == b->overlay_density &&
           a->view_rotation == b->view_rotation &&
           a->view_flip_h == b->view_flip_h &&
           a->view_flip_v == b->view_flip_v &&
           a->solve_assist_preset == b->solve_assist_preset;
}
