#include "finder_prefs.h"

#include <string.h>

#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "nvs.h"

#include "app_log.h"
#include "finder_config.h"

static const char *TAG = FINDER_TAG_APP;

static finder_prefs_t s_prefs;
static SemaphoreHandle_t s_lock = NULL;
static bool s_initialized = false;
static bool s_dirty = false;
static int64_t s_save_due_us = 0;

static int64_t now_us(void)
{
    return esp_timer_get_time();
}

static bool write_locked(void)
{
    uint8_t blob[FINDER_PREFS_BLOB_SIZE];
    finder_prefs_pack(&s_prefs, blob);

    nvs_handle_t handle;
    esp_err_t err = nvs_open(FINDER_NVS_PREFS_NS, NVS_READWRITE, &handle);
    if (err == ESP_OK) {
        err = nvs_set_blob(handle, FINDER_PREFS_NVS_KEY, blob, sizeof(blob));
        if (err == ESP_OK) {
            err = nvs_commit(handle);
        }
        nvs_close(handle);
    }
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "display prefs save failed: %s", esp_err_to_name(err));
        s_dirty = true;
        s_save_due_us = now_us() + (int64_t)FINDER_PREFS_SAVE_RETRY_MS * 1000;
        return false;
    }
    s_dirty = false;
    return true;
}

esp_err_t finder_prefs_init(void)
{
    if (s_lock == NULL) {
        s_lock = xSemaphoreCreateMutex();
        if (s_lock == NULL) {
            return ESP_ERR_NO_MEM;
        }
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    finder_prefs_defaults(&s_prefs);
    s_dirty = false;
    bool need_save = false;
    nvs_handle_t handle;
    esp_err_t err = nvs_open(FINDER_NVS_PREFS_NS, NVS_READWRITE, &handle);
    if (err == ESP_OK) {
        uint8_t blob[FINDER_PREFS_BLOB_SIZE];
        size_t len = sizeof(blob);
        esp_err_t get = nvs_get_blob(handle, FINDER_PREFS_NVS_KEY, blob, &len);
        if (get == ESP_OK) {
            finder_prefs_t loaded;
            if (len == sizeof(blob) && finder_prefs_unpack(blob, len, &loaded)) {
                s_prefs = loaded;
                uint8_t repacked[FINDER_PREFS_BLOB_SIZE];
                finder_prefs_pack(&s_prefs, repacked);
                need_save = memcmp(repacked, blob, sizeof(blob)) != 0;
            } else {
                ESP_LOGW(TAG, "display prefs invalid, using defaults");
                finder_prefs_defaults(&s_prefs);
                need_save = true;
            }
        } else if (get == ESP_ERR_NVS_NOT_FOUND) {
            finder_prefs_defaults(&s_prefs);
            need_save = true;
        } else {
            ESP_LOGW(TAG, "display prefs read failed: %s", esp_err_to_name(get));
            finder_prefs_defaults(&s_prefs);
            need_save = true;
        }
        nvs_close(handle);
    } else {
        ESP_LOGW(TAG, "display prefs namespace unavailable: %s", esp_err_to_name(err));
        /* Keep running on RAM defaults; never touch the pairing namespace. */
    }
    s_initialized = true;
    if (need_save) {
        s_dirty = true;
        s_save_due_us = now_us() + (int64_t)FINDER_PREFS_INIT_SAVE_DELAY_MS * 1000;
    }
    ESP_LOGI(TAG, "display prefs: theme %u brightness %u%% timeout %us reticle %u density %u rot %u flip %u/%u",
             (unsigned)s_prefs.theme, (unsigned)s_prefs.brightness,
             (unsigned)s_prefs.screen_timeout_s, (unsigned)s_prefs.reticle_mode,
             (unsigned)s_prefs.overlay_density, (unsigned)s_prefs.view_rotation,
             (unsigned)s_prefs.view_flip_h, (unsigned)s_prefs.view_flip_v);
    xSemaphoreGive(s_lock);
    return ESP_OK;
}

void finder_prefs_get(finder_prefs_t *out)
{
    if (out == NULL) {
        return;
    }
    if (s_lock == NULL) {
        finder_prefs_defaults(out);
        return;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    *out = s_prefs;
    xSemaphoreGive(s_lock);
}

bool finder_prefs_update(const finder_prefs_t *candidate)
{
    if (candidate == NULL || s_lock == NULL) {
        return false;
    }
    finder_prefs_t next = *candidate;
    if (!finder_prefs_sanitize(&next, NULL)) {
        return false;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (finder_prefs_equal(&s_prefs, &next)) {
        xSemaphoreGive(s_lock);
        return false;
    }
    s_prefs = next;
    s_dirty = true;
    s_save_due_us = now_us() + (int64_t)FINDER_PREFS_DEBOUNCE_MS * 1000;
    xSemaphoreGive(s_lock);
    return true;
}

void finder_prefs_tick(void)
{
    if (s_lock == NULL) {
        return;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s_initialized && s_dirty && now_us() >= s_save_due_us) {
        write_locked();
    }
    xSemaphoreGive(s_lock);
}

bool finder_prefs_flush(void)
{
    if (s_lock == NULL) {
        return true;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    bool ok = true;
    if (s_initialized && s_dirty) {
        ok = write_locked();
    }
    xSemaphoreGive(s_lock);
    return ok;
}
