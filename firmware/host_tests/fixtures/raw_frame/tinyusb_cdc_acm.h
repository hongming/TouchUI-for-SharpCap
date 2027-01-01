#pragma once
#include <stddef.h>
#include "esp_err.h"
#define TINYUSB_CDC_ACM_0 0
esp_err_t tinyusb_cdcacm_read(int itf, uint8_t *buf, size_t len, size_t *out);
size_t tinyusb_cdcacm_write_queue(int itf, const uint8_t *data, size_t size);
esp_err_t tinyusb_cdcacm_write_flush(int itf, unsigned t);
