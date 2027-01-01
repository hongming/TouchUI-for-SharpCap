/* 15R4A-4 host-only FreeRTOS shim for compiling the real firmware main.c. */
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
typedef struct { int d; } StaticQueue_t;
typedef unsigned UBaseType_t;
#define portMAX_DELAY 0xffffffffu
#define portTICK_PERIOD_MS 1
#define pdTRUE 1
#define pdFALSE 0
#define pdPASS 1
#define pdFAIL 0
#define tskNO_AFFINITY 0x7fffffff
#define pdMS_TO_TICKS(ms) ((TickType_t)(ms))
#define configTICK_RATE_HZ 1000
#define portBYTE_ALIGNMENT 4
