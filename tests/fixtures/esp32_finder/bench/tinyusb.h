#pragma once
#include "esp_err.h"
typedef struct { int d; } tinyusb_config_t;
#define TINYUSB_DEFAULT_CONFIG() ((tinyusb_config_t){0})
esp_err_t tinyusb_driver_install(const tinyusb_config_t *c);
