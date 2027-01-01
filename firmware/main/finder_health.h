/* Phase 14R1: firmware resource readiness / low-memory failure state.
 *
 * Pure-C state shared by startup and fallback paths so a failed critical
 * allocation never produces a "ready" claim or a NULL dereference.  Optional
 * diagnostics failure is tracked separately and does not block readiness.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef enum {
    FINDER_RES_USB_LINK = 0,
    FINDER_RES_RESPONSE_POOL,
    FINDER_RES_CMD_TASK,
    FINDER_RES_PREVIEW_BUFFERS,
    FINDER_RES_PREVIEW_TASK,
    FINDER_RES_DIAG_PERF,
    FINDER_RES_COUNT
} finder_res_t;

void finder_health_init(void);
void finder_health_set_ready(finder_res_t res, bool ready);
void finder_health_mark_failed(finder_res_t res);
bool finder_health_resource_ok(finder_res_t res);
bool finder_health_critical_ready(void);
void finder_health_note_alloc_failure(void);
uint32_t finder_health_alloc_failure_count(void);
const char *finder_health_resource_name(finder_res_t res);
size_t finder_health_missing_summary(char *buf, size_t len);
