/* TouchUI Finder — NVS-backed display preferences (debounced writes).
 *
 * Stored in a dedicated NVS namespace (FINDER_NVS_PREFS_NS), completely
 * separate from the USB pairing identity namespace ("touchui"). Loading or
 * repairing preferences never erases or modifies pairing data.
 */
#pragma once

#include "esp_err.h"
#include "finder_prefs_core.h"

/* Load and validate persisted preferences. Missing or corrupt data falls back
 * to defaults and schedules a debounced repair write. Safe to call once at
 * startup after nvs_flash_init(). */
esp_err_t finder_prefs_init(void);

/* Current validated preferences (RAM copy). */
void finder_prefs_get(finder_prefs_t *out);

/* Submit updated preferences. The candidate is validated/clamped; if anything
 * changed the new values become active immediately in RAM and a single
 * delayed NVS write is scheduled (further updates push the deadline out, so
 * slider drags never write flash per step). Returns true if changed. */
bool finder_prefs_update(const finder_prefs_t *candidate);

/* Call periodically (UI timer). Performs the delayed NVS write when due. */
void finder_prefs_tick(void);

/* Force the pending write now (e.g. clean shutdown/test). Returns true if no
 * write was pending or the write succeeded. */
bool finder_prefs_flush(void);
