/* Host-only FreeRTOS stand-in for the raw-frame USB link host harness
 * (L1 offline tests; never part of the firmware).  The host harness links a
 * polled single-thread task/semaphore model with a virtual clock; these
 * declarations only let the real firmware/main/usb_link.c and the harness
 * translation unit compile on a desktop host. */
#pragma once
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
typedef void *SemaphoreHandle_t;
typedef int BaseType_t;
typedef void *TaskHandle_t;
typedef uint32_t TickType_t;
typedef void (*TaskFunction_t)(void *);
typedef uint8_t StackType_t;
typedef struct { int d; } StaticSemaphore_t;
typedef struct { int d; } StaticTask_t;
typedef int portMUX_TYPE;
#define portMUX_INITIALIZER_UNLOCKED 0
#define portMAX_DELAY 0xffffffffu
#define portTICK_PERIOD_MS 1
#define pdTRUE 1
#define pdFALSE 0
#define pdPASS 1
#define pdFAIL 0
#define pdMS_TO_TICKS(ms) ((TickType_t)(ms))
#define tskNO_AFFINITY 0x7fffffff
#define taskENTER_CRITICAL(x) ((void)(x))
#define taskEXIT_CRITICAL(x) ((void)(x))
#include "freertos/task.h"
#include "freertos/semphr.h"
#include "freertos/idf_additions.h"
#include "freertos/queue.h"
