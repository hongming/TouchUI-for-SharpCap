/* Phase 12B: NVS persistence for the non-sensitive last-used camera pref.
 * Stored in finder_prefs namespace under a separate key, never in the USB
 * pairing namespace and never treated as connection/pairing authorization. */
#pragma once

#include <stdbool.h>
#include "esp_err.h"
#include "finder_camera.h"

esp_err_t finder_camera_store_load(finder_camera_pref_t *out);
esp_err_t finder_camera_store_save(const finder_camera_pref_t *pref);
