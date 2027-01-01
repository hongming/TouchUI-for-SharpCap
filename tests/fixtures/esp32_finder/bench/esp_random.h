#pragma once
#include <stddef.h>
#include <stdint.h>
void esp_fill_random(void *b, size_t n);
uint32_t esp_random(void);
