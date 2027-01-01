/* Phase 14R1: firmware resource readiness / low-memory failure state. */
#include "finder_health.h"

#include <stdio.h>
#include <string.h>

static bool s_ready[FINDER_RES_COUNT];
static bool s_failed[FINDER_RES_COUNT];
static uint32_t s_alloc_failures;

static bool valid_res(finder_res_t res)
{
    return (int)res >= 0 && (int)res < (int)FINDER_RES_COUNT;
}

void finder_health_init(void)
{
    memset(s_ready, 0, sizeof(s_ready));
    memset(s_failed, 0, sizeof(s_failed));
    s_alloc_failures = 0;
    /* Diagnostics are optional: only an explicit diagnostic allocation
     * failure clears this bit and never blocks critical readiness. */
    s_ready[FINDER_RES_DIAG_PERF] = true;
}

void finder_health_set_ready(finder_res_t res, bool ready)
{
    if (!valid_res(res)) {
        return;
    }
    s_ready[res] = ready;
    s_failed[res] = !ready;
}

void finder_health_mark_failed(finder_res_t res)
{
    if (!valid_res(res)) {
        return;
    }
    s_ready[res] = false;
    s_failed[res] = true;
}

bool finder_health_resource_ok(finder_res_t res)
{
    if (!valid_res(res)) {
        return false;
    }
    return s_ready[res];
}

bool finder_health_critical_ready(void)
{
    for (int i = 0; i < (int)FINDER_RES_COUNT; i++) {
        if ((finder_res_t)i == FINDER_RES_DIAG_PERF) {
            continue;
        }
        if (!s_ready[i]) {
            return false;
        }
    }
    return true;
}

void finder_health_note_alloc_failure(void)
{
    if (s_alloc_failures < UINT32_MAX) {
        s_alloc_failures++;
    }
}

uint32_t finder_health_alloc_failure_count(void)
{
    return s_alloc_failures;
}

const char *finder_health_resource_name(finder_res_t res)
{
    switch (res) {
    case FINDER_RES_USB_LINK:
        return "usb_link";
    case FINDER_RES_RESPONSE_POOL:
        return "response_buffers";
    case FINDER_RES_CMD_TASK:
        return "cmd_task";
    case FINDER_RES_PREVIEW_BUFFERS:
        return "preview_buffers";
    case FINDER_RES_PREVIEW_TASK:
        return "preview_task";
    case FINDER_RES_DIAG_PERF:
        return "diag_perf";
    default:
        return "unknown";
    }
}

size_t finder_health_missing_summary(char *buf, size_t len)
{
    if (buf == NULL || len == 0) {
        return 0;
    }
    buf[0] = '\0';
    size_t used = 0;
    for (int i = 0; i < (int)FINDER_RES_COUNT; i++) {
        if ((finder_res_t)i == FINDER_RES_DIAG_PERF) {
            continue;
        }
        if (s_ready[i]) {
            continue;
        }
        const char *name = finder_health_resource_name((finder_res_t)i);
        if (name == NULL) {
            name = "unknown";
        }
        int n = snprintf(buf + used, len - used, "%s%s",
                         used > 0 ? "," : "", name);
        if (n < 0 || (size_t)n >= len - used) {
            used = len - 1;
            break;
        }
        used += (size_t)n;
    }
    if (used == 0) {
        snprintf(buf, len, "none");
    }
    return strlen(buf);
}
