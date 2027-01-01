/* Host unit tests for finder_prefs_core (no ESP-IDF needed).
 * Build/run via tests/test_finder_prefs.py. */
#include "finder_prefs_core.h"

#include <stdio.h>
#include <string.h>

static int failures = 0;

#define CHECK(cond) do { \
    if (!(cond)) { \
        fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
        failures++; \
    } \
} while (0)

static uint32_t crc32_ref(const uint8_t *data, size_t len)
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

static void seal(uint8_t blob[FINDER_PREFS_BLOB_SIZE])
{
    uint32_t crc = crc32_ref(blob, 16);
    blob[16] = (uint8_t)(crc & 0xFFu);
    blob[17] = (uint8_t)((crc >> 8) & 0xFFu);
    blob[18] = (uint8_t)((crc >> 16) & 0xFFu);
    blob[19] = (uint8_t)((crc >> 24) & 0xFFu);
}

int main(void)
{
    finder_prefs_t p, q;
    uint8_t blob[FINDER_PREFS_BLOB_SIZE];
    uint8_t bad[FINDER_PREFS_BLOB_SIZE];
    bool changed = false;

    /* 1. defaults match current display behaviour */
    finder_prefs_defaults(&p);
    CHECK(p.schema_version == FINDER_PREFS_SCHEMA_VERSION);
    CHECK(p.theme == FINDER_PREFS_THEME_DAY);
    CHECK(p.brightness == 60);
    CHECK(p.screen_timeout_s == 0);
    CHECK(p.reticle_mode == FINDER_PREFS_RETICLE_CROSSHAIR);
    CHECK(p.overlay_density == FINDER_PREFS_DENSITY_NORMAL);
    CHECK(p.view_rotation == FINDER_PREFS_ROTATION_0);
    CHECK(p.view_flip_h == 0);
    CHECK(p.view_flip_v == 0);
    CHECK(p.solve_assist_preset == FINDER_PREFS_DEFAULT_ASSIST_PRESET);
    CHECK(finder_prefs_assist_exposure_ms(p.solve_assist_preset) == 2000);
    CHECK(finder_prefs_assist_exposure_ms(0) == 500);
    CHECK(finder_prefs_assist_exposure_ms(4) == 5000);
    CHECK(finder_prefs_theme_brightness(FINDER_PREFS_THEME_DAY) == 60);
    CHECK(finder_prefs_theme_brightness(FINDER_PREFS_THEME_DUSK) == 60);
    CHECK(finder_prefs_theme_brightness(FINDER_PREFS_THEME_NIGHT) == 60);
    CHECK(finder_prefs_theme_brightness(FINDER_PREFS_THEME_DEEP_NIGHT) == 60);

    /* 2. pack/unpack round trip */
    p.theme = FINDER_PREFS_THEME_NIGHT;
    p.brightness = 42;
    p.screen_timeout_s = 180;
    p.reticle_mode = FINDER_PREFS_RETICLE_TELRAD;
    p.overlay_density = FINDER_PREFS_DENSITY_EXPLORE;
    p.view_rotation = FINDER_PREFS_ROTATION_270;
    p.view_flip_h = 1;
    p.view_flip_v = 1;
    p.solve_assist_preset = FINDER_PREFS_ASSIST_PRESET_3S;
    CHECK(finder_prefs_pack(&p, blob) == FINDER_PREFS_BLOB_SIZE);
    CHECK(finder_prefs_unpack(blob, sizeof(blob), &q));
    CHECK(finder_prefs_equal(&p, &q));

    /* 3. bounds: numeric clamp, invalid enums fall back to defaults */
    p.brightness = 0;
    p.screen_timeout_s = 5;
    p.theme = 9;
    p.reticle_mode = 200;
    p.overlay_density = 77;
    p.view_rotation = 9;
    p.view_flip_h = 7;
    p.view_flip_v = 5;
    p.solve_assist_preset = 99;
    CHECK(finder_prefs_sanitize(&p, &changed));
    CHECK(changed);
    CHECK(p.brightness == FINDER_PREFS_BRIGHTNESS_MIN);
    CHECK(p.screen_timeout_s == FINDER_PREFS_TIMEOUT_MIN_ACTIVE);
    CHECK(p.theme == FINDER_PREFS_DEFAULT_THEME);
    CHECK(p.reticle_mode == FINDER_PREFS_DEFAULT_RETICLE);
    CHECK(p.overlay_density == FINDER_PREFS_DEFAULT_DENSITY);
    CHECK(p.view_rotation == FINDER_PREFS_ROTATION_0);
    CHECK(p.view_flip_h == 1);
    CHECK(p.view_flip_v == 1);
    CHECK(p.solve_assist_preset == FINDER_PREFS_DEFAULT_ASSIST_PRESET);

    finder_prefs_defaults(&p);
    p.brightness = 255;
    p.screen_timeout_s = 60000;
    CHECK(finder_prefs_sanitize(&p, &changed));
    CHECK(p.brightness == FINDER_PREFS_BRIGHTNESS_MAX);
    CHECK(p.screen_timeout_s == FINDER_PREFS_TIMEOUT_MAX);

    /* 4. pack clamps a bad candidate instead of persisting out-of-range */
    p.theme = 99;
    p.brightness = 0;
    CHECK(finder_prefs_pack(&p, blob) == FINDER_PREFS_BLOB_SIZE);
    CHECK(finder_prefs_unpack(blob, sizeof(blob), &q));
    CHECK(q.theme == FINDER_PREFS_DEFAULT_THEME);
    CHECK(q.brightness == FINDER_PREFS_BRIGHTNESS_MIN);

    /* 5. corruption recovery: bad magic, bad CRC, flipped payload, truncation */
    finder_prefs_defaults(&p);
    p.brightness = 33;
    finder_prefs_pack(&p, blob);

    memcpy(bad, blob, sizeof(bad));
    bad[0] ^= 0xFF;
    CHECK(!finder_prefs_unpack(bad, sizeof(bad), &q));
    CHECK(q.brightness == FINDER_PREFS_DEFAULT_BRIGHTNESS);

    memcpy(bad, blob, sizeof(bad));
    bad[7] ^= 0x01;
    CHECK(!finder_prefs_unpack(bad, sizeof(bad), &q));
    CHECK(q.brightness == FINDER_PREFS_DEFAULT_BRIGHTNESS);

    memcpy(bad, blob, sizeof(bad));
    bad[18] ^= 0x80;
    CHECK(!finder_prefs_unpack(bad, sizeof(bad), &q));
    CHECK(q.brightness == FINDER_PREFS_DEFAULT_BRIGHTNESS);

    CHECK(!finder_prefs_unpack(blob, sizeof(blob) - 1, &q));
    CHECK(!finder_prefs_unpack(NULL, sizeof(blob), &q));
    CHECK(!finder_prefs_unpack(blob, 0, &q));
    CHECK(q.schema_version == FINDER_PREFS_SCHEMA_VERSION);
    CHECK(q.brightness == FINDER_PREFS_DEFAULT_BRIGHTNESS);

    /* 6. migration: v0 blob with valid CRC is upgraded and fields kept */
    memset(bad, 0, sizeof(bad));
    bad[0] = 'F'; bad[1] = 'P'; bad[2] = 'R'; bad[3] = 'F';
    bad[4] = 0;    /* schema 0 */
    bad[6] = 1; /* legacy red theme id */
    bad[7] = 45;
    bad[8] = 1u; /* legacy open-crosshair byte */
    bad[9] = FINDER_PREFS_DENSITY_SPARSE;
    bad[10] = 90; bad[11] = 0;
    seal(bad);
    CHECK(finder_prefs_unpack(bad, sizeof(bad), &q));
    CHECK(q.schema_version == FINDER_PREFS_SCHEMA_VERSION);
    CHECK(q.theme == FINDER_PREFS_THEME_NIGHT);
    CHECK(q.brightness == 60); /* legacy migrated to 60% default */
    CHECK(q.screen_timeout_s == 90); /* other fields preserved */
    CHECK(q.reticle_mode == FINDER_PREFS_RETICLE_CROSSHAIR); /* v6 default */
    CHECK(q.overlay_density == FINDER_PREFS_DENSITY_MINIMAL);

    /* 7. out-of-range fields in a valid-CRC blob are safely repaired */
    memset(bad, 0, sizeof(bad));
    bad[0] = 'F'; bad[1] = 'P'; bad[2] = 'R'; bad[3] = 'F';
    bad[4] = FINDER_PREFS_SCHEMA_VERSION;
    bad[6] = 250;
    bad[7] = 250;
    bad[10] = 0xFF; bad[11] = 0xFF;
    seal(bad);
    CHECK(finder_prefs_unpack(bad, sizeof(bad), &q));
    CHECK(q.theme == FINDER_PREFS_DEFAULT_THEME);
    CHECK(q.brightness == FINDER_PREFS_BRIGHTNESS_MAX);
    CHECK(q.screen_timeout_s == FINDER_PREFS_TIMEOUT_MAX);

    /* 7b. schema v4 -> v6: keep theme/timeout, refresh brightness to 60% and
     * adopt the Phase 04 reticle default */
    finder_prefs_defaults(&p);
    p.schema_version = 4;
    p.theme = FINDER_PREFS_THEME_NIGHT;
    p.brightness = 15;
    p.screen_timeout_s = 30;
    finder_prefs_pack(&p, bad);
    bad[4] = 4;
    seal(bad);
    CHECK(finder_prefs_unpack(bad, sizeof(bad), &q));
    CHECK(q.schema_version == FINDER_PREFS_SCHEMA_VERSION);
    CHECK(q.theme == FINDER_PREFS_THEME_NIGHT);
    CHECK(q.brightness == 60);
    CHECK(q.screen_timeout_s == 30);
    CHECK(q.reticle_mode == FINDER_PREFS_RETICLE_CROSSHAIR);

    /* 7c. schema v5 -> v6: preserve user theme/brightness/timeout/density,
     * only select the new reticle default. */
    finder_prefs_defaults(&p);
    p.schema_version = 5;
    p.theme = FINDER_PREFS_THEME_DEEP_NIGHT;
    p.brightness = 91;
    p.screen_timeout_s = 60;
    p.reticle_mode = FINDER_PREFS_RETICLE_OFF;
    p.overlay_density = FINDER_PREFS_DENSITY_NORMAL;
    finder_prefs_pack(&p, bad);
    bad[4] = 5;
    seal(bad);
    CHECK(finder_prefs_unpack(bad, sizeof(bad), &q));
    CHECK(q.schema_version == FINDER_PREFS_SCHEMA_VERSION);
    CHECK(q.theme == FINDER_PREFS_THEME_DEEP_NIGHT);
    CHECK(q.brightness == 91);
    CHECK(q.screen_timeout_s == 60);
    CHECK(q.reticle_mode == FINDER_PREFS_RETICLE_CROSSHAIR);
    CHECK(q.overlay_density == FINDER_PREFS_DENSITY_NORMAL);

    /* 7d. schema v6 -> v7: preserve all v6 fields; orientation defaults to
     * 0 deg / no flips, ignoring stale padding bytes 12-14. */
    finder_prefs_defaults(&p);
    p.schema_version = 6;
    p.theme = FINDER_PREFS_THEME_DUSK;
    p.brightness = 73;
    p.reticle_mode = FINDER_PREFS_RETICLE_TELRAD;
    p.overlay_density = FINDER_PREFS_DENSITY_EXPLORE;
    finder_prefs_pack(&p, bad);
    bad[4] = 6;
    bad[12] = 3;
    bad[13] = 1;
    bad[14] = 1;
    seal(bad);
    CHECK(finder_prefs_unpack(bad, sizeof(bad), &q));
    CHECK(q.schema_version == FINDER_PREFS_SCHEMA_VERSION);
    CHECK(q.theme == FINDER_PREFS_THEME_DUSK);
    CHECK(q.brightness == 73);
    /* v6/v7 legacy reticle 3 (fixed-pixel center circle) -> Crosshair. */
    CHECK(q.reticle_mode == FINDER_PREFS_RETICLE_CROSSHAIR);
    CHECK(q.overlay_density == FINDER_PREFS_DENSITY_EXPLORE);
    CHECK(q.view_rotation == FINDER_PREFS_ROTATION_0);
    CHECK(q.view_flip_h == 0);
    CHECK(q.view_flip_v == 0);

    /* 7f. schema v7 -> v8: Off stays Off; Open crosshair / Crosshair /
     * fixed-pixel circle map to Crosshair. */
    uint8_t legacy_modes[4] = {0u, 1u, 2u, 3u};
    uint8_t expected_modes[4] = {FINDER_PREFS_RETICLE_OFF,
                                 FINDER_PREFS_RETICLE_CROSSHAIR,
                                 FINDER_PREFS_RETICLE_CROSSHAIR,
                                 FINDER_PREFS_RETICLE_CROSSHAIR};
    for (int i = 0; i < 4; i++) {
        finder_prefs_defaults(&p);
        p.schema_version = 7;
        p.reticle_mode = legacy_modes[i];
        finder_prefs_pack(&p, bad);
        bad[4] = 7;
        seal(bad);
        CHECK(finder_prefs_unpack(bad, sizeof(bad), &q));
        CHECK(q.schema_version == FINDER_PREFS_SCHEMA_VERSION);
        CHECK(q.reticle_mode == expected_modes[i]);
        CHECK(q.solve_assist_preset == FINDER_PREFS_DEFAULT_ASSIST_PRESET);
    }
    /* 7g. schema v8 -> v9: preserve all v8 fields; assist preference 2 s. */
    finder_prefs_defaults(&p);
    p.schema_version = 8;
    p.theme = FINDER_PREFS_THEME_NIGHT;
    p.reticle_mode = FINDER_PREFS_RETICLE_PRECISION;
    p.view_rotation = FINDER_PREFS_ROTATION_180;
    p.solve_assist_preset = FINDER_PREFS_ASSIST_PRESET_5S;
    finder_prefs_pack(&p, bad);
    bad[4] = 8;
    bad[5] = 4;
    seal(bad);
    CHECK(finder_prefs_unpack(bad, sizeof(bad), &q));
    CHECK(q.schema_version == FINDER_PREFS_SCHEMA_VERSION);
    CHECK(q.theme == FINDER_PREFS_THEME_NIGHT);
    CHECK(q.reticle_mode == FINDER_PREFS_RETICLE_PRECISION);
    CHECK(q.view_rotation == FINDER_PREFS_ROTATION_180);
    CHECK(q.solve_assist_preset == FINDER_PREFS_DEFAULT_ASSIST_PRESET);

    /* 7e. equality notices orientation-only changes. */
    finder_prefs_defaults(&p);
    q = p;
    q.view_rotation = FINDER_PREFS_ROTATION_90;
    CHECK(!finder_prefs_equal(&p, &q));
    q = p;
    q.view_flip_h = 1;
    CHECK(!finder_prefs_equal(&p, &q));
    q = p;
    q.view_flip_v = 1;
    CHECK(!finder_prefs_equal(&p, &q));
    q = p;
    q.solve_assist_preset = FINDER_PREFS_ASSIST_PRESET_5S;
    CHECK(!finder_prefs_equal(&p, &q));

    /* 8. unknown newer schema with valid CRC is rejected -> defaults */
    finder_prefs_defaults(&p);
    p.brightness = 55;
    finder_prefs_pack(&p, bad);
    bad[4] = FINDER_PREFS_SCHEMA_VERSION + 1;
    seal(bad);
    CHECK(!finder_prefs_unpack(bad, sizeof(bad), &q));
    CHECK(q.brightness == FINDER_PREFS_DEFAULT_BRIGHTNESS);

    if (failures == 0) {
        printf("finder_prefs_core: all checks passed\n");
        return 0;
    }
    printf("finder_prefs_core: %d failure(s)\n", failures);
    return 1;
}
