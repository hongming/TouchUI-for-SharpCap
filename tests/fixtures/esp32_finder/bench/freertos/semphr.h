#pragma once
#include "FreeRTOS.h"
SemaphoreHandle_t xSemaphoreCreateBinaryStatic(StaticSemaphore_t *s);
SemaphoreHandle_t xSemaphoreCreateMutexStatic(StaticSemaphore_t *s);
TickType_t xSemaphoreTake(SemaphoreHandle_t s, TickType_t wait);
BaseType_t xSemaphoreGive(SemaphoreHandle_t s);
BaseType_t xSemaphoreGiveFromISR(SemaphoreHandle_t s, BaseType_t *woken);
BaseType_t xSemaphoreTakeFromISR(SemaphoreHandle_t s, BaseType_t *woken);
#include <stdlib.h>
#include <string.h>
#define xSemaphoreCreateMutex() ((SemaphoreHandle_t)calloc(1, 8))
#define xSemaphoreCreateBinary() ((SemaphoreHandle_t)calloc(1, 8))
