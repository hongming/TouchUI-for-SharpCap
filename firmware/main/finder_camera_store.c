#include "finder_camera_store.h"

#include <string.h>
#include "nvs.h"
#include "finder_config.h"

esp_err_t finder_camera_store_load(finder_camera_pref_t *out)
{
    if (out == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    finder_camera_pref_defaults(out);
    nvs_handle_t handle;
    esp_err_t err = nvs_open(FINDER_NVS_PREFS_NS, NVS_READONLY, &handle);
    if (err != ESP_OK) {
        return err;
    }
    uint8_t blob[FINDER_CAMERA_PREF_BLOB_SIZE];
    size_t len = sizeof(blob);
    err = nvs_get_blob(handle, FINDER_CAMERA_PREF_NVS_KEY, blob, &len);
    nvs_close(handle);
    if (err != ESP_OK) {
        finder_camera_pref_defaults(out);
        return err;
    }
    if (len != FINDER_CAMERA_PREF_BLOB_SIZE ||
        !finder_camera_pref_unpack(blob, len, out)) {
        finder_camera_pref_defaults(out);
        return ESP_ERR_INVALID_RESPONSE;
    }
    return ESP_OK;
}

esp_err_t finder_camera_store_save(const finder_camera_pref_t *pref)
{
    if (pref == NULL || !pref->valid) {
        return ESP_ERR_INVALID_ARG;
    }
    uint8_t blob[FINDER_CAMERA_PREF_BLOB_SIZE];
    if (finder_camera_pref_pack(pref, blob, sizeof(blob)) != sizeof(blob)) {
        return ESP_ERR_INVALID_ARG;
    }
    nvs_handle_t handle;
    esp_err_t err = nvs_open(FINDER_NVS_PREFS_NS, NVS_READWRITE, &handle);
    if (err != ESP_OK) {
        return err;
    }
    err = nvs_set_blob(handle, FINDER_CAMERA_PREF_NVS_KEY, blob, sizeof(blob));
    if (err == ESP_OK) {
        err = nvs_commit(handle);
    }
    nvs_close(handle);
    return err;
}
