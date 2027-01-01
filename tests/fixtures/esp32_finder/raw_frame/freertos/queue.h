#pragma once
typedef void *QueueHandle_t;
typedef struct { int d; } StaticQueue_t;
typedef unsigned UBaseType_t;
QueueHandle_t xQueueCreateStatic(UBaseType_t len, UBaseType_t item, uint8_t *storage, StaticQueue_t *q);
BaseType_t xQueueSend(QueueHandle_t q, const void *item, TickType_t wait);
BaseType_t xQueueReceive(QueueHandle_t q, void *item, TickType_t wait);
UBaseType_t uxQueueMessagesWaiting(QueueHandle_t q);
