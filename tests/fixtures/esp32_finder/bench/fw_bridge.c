/* 15R4A-4 host-only: ESP-side runtime shims shared by the firmware TU
 * (compiled with P15_MAIN_UNDER_TEST, includes the real firmware main.c) and
 * the bench TU.  Not product code. */
#include <stdint.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include "nvs.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"
#include "freertos/queue.h"
#include "esp_err.h"
#include "bsp/esp-bsp.h"
#include "esp_heap_caps.h"
#include "esp_system.h"
extern void p15_lock_enter(void);
extern void p15_lock_exit(void);
bool bsp_display_lock(uint32_t timeout_ms) { (void)timeout_ms; p15_lock_enter(); return true; }
void bsp_display_unlock(void) { p15_lock_exit(); }
void heap_caps_get_info(multi_heap_info_t *i, uint32_t c) { (void)c; memset(i, 0, sizeof(*i)); i->total_free_bytes = 4u << 20; i->largest_free_block = 2u << 20; }
const char *esp_err_to_name(esp_err_t e) { (void)e; return "err"; }
esp_reset_reason_t esp_reset_reason(void) { return ESP_RST_POWERON; }
void esp_restart(void) {}
uint32_t esp_get_free_heap_size(void) { return 1u << 20; }
esp_err_t nvs_open(const char *ns, int mode, nvs_handle_t *h) { (void)ns; (void)mode; if (h) *h = 1; return ESP_OK; }
esp_err_t nvs_get_str(nvs_handle_t h, const char *k, char *o, size_t *l) { (void)h; (void)k; (void)o; (void)l; return 0x1102; }
esp_err_t nvs_set_str(nvs_handle_t h, const char *k, const char *v) { (void)h; (void)k; (void)v; return ESP_OK; }
esp_err_t nvs_get_blob(nvs_handle_t h, const char *k, void *o, size_t *l) { (void)h; (void)k; (void)o; (void)l; return 0x1102; }
esp_err_t nvs_set_blob(nvs_handle_t h, const char *k, const void *v, size_t l) { (void)h; (void)k; (void)v; (void)l; return ESP_OK; }
esp_err_t nvs_erase_key(nvs_handle_t h, const char *k) { (void)h; (void)k; return ESP_OK; }
esp_err_t nvs_commit(nvs_handle_t h) { (void)h; return ESP_OK; }
void nvs_close(nvs_handle_t h) { (void)h; }
void p15_app_main_mark_ready(void) {}
