#pragma once
#include "FreeRTOS.h"
TaskHandle_t xTaskCreateStatic(TaskFunction_t fn, const char *name, uint32_t stack, void *arg, unsigned prio, StackType_t *sb, StaticTask_t *t);
BaseType_t xTaskCreatePinnedToCore(TaskFunction_t fn, const char *name, uint32_t stack, void *arg, unsigned prio, TaskHandle_t *out, int core);
BaseType_t xTaskCreate(TaskFunction_t fn, const char *name, uint32_t stack, void *arg, unsigned prio, TaskHandle_t *out);
void vTaskDelay(TickType_t t);
TickType_t xTaskGetTickCount(void);
void vTaskDelete(TaskHandle_t h);
const char *pcTaskGetName(TaskHandle_t h);
