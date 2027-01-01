/* Host unit tests for finder_health readiness/failure-state helpers. */
#include "finder_health.h"

#include <stdio.h>
#include <string.h>

static int failures = 0;

#define CHECK(cond) do { \
    if (!(cond)) { \
        fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
        failures++; \
    } \
} while (0)

int main(void)
{
    char buf[96];
    finder_health_init();
    CHECK(!finder_health_critical_ready());
    CHECK(finder_health_resource_ok(FINDER_RES_DIAG_PERF));
    CHECK(!finder_health_resource_ok(FINDER_RES_RESPONSE_POOL));
    CHECK(finder_health_missing_summary(buf, sizeof(buf)) > 0);
    CHECK(strstr(buf, "response_buffers") != NULL);
    CHECK(strstr(buf, "preview_buffers") != NULL);
    CHECK(strstr(buf, "cmd_task") != NULL);
    CHECK(strstr(buf, "usb_link") != NULL);
    CHECK(strstr(buf, "diag_perf") == NULL);

    /* All critical resources ready, diagnostics explicitly failed: still ready. */
    finder_health_set_ready(FINDER_RES_USB_LINK, true);
    finder_health_set_ready(FINDER_RES_RESPONSE_POOL, true);
    finder_health_set_ready(FINDER_RES_CMD_TASK, true);
    finder_health_set_ready(FINDER_RES_PREVIEW_BUFFERS, true);
    finder_health_set_ready(FINDER_RES_PREVIEW_TASK, true);
    CHECK(finder_health_critical_ready());
    finder_health_missing_summary(buf, sizeof(buf));
    CHECK(strcmp(buf, "none") == 0);
    finder_health_mark_failed(FINDER_RES_DIAG_PERF);
    CHECK(!finder_health_resource_ok(FINDER_RES_DIAG_PERF));
    CHECK(finder_health_critical_ready());
    finder_health_missing_summary(buf, sizeof(buf));
    CHECK(strcmp(buf, "none") == 0);

    /* A key failure withdraws readiness and produces a bounded explanation. */
    finder_health_mark_failed(FINDER_RES_RESPONSE_POOL);
    CHECK(!finder_health_critical_ready());
    CHECK(finder_health_missing_summary(buf, sizeof(buf)) > 0);
    CHECK(strcmp(buf, "response_buffers") == 0);
    finder_health_mark_failed(FINDER_RES_USB_LINK);
    finder_health_missing_summary(buf, sizeof(buf));
    CHECK(strstr(buf, "usb_link,response_buffers") != NULL);

    /* Small buffer truncation stays bounded/NUL-terminated. */
    char tiny[6];
    memset(tiny, 'x', sizeof(tiny));
    CHECK(finder_health_missing_summary(tiny, sizeof(tiny)) <= sizeof(tiny) - 1);
    CHECK(tiny[sizeof(tiny) - 1] == '\0');
    CHECK(finder_health_missing_summary(NULL, 10) == 0);
    CHECK(finder_health_missing_summary(buf, 0) == 0);

    /* Null/out-of-range safety and failure counters. */
    finder_health_set_ready(FINDER_RES_COUNT, true);
    finder_health_mark_failed(FINDER_RES_COUNT);
    CHECK(!finder_health_resource_ok(FINDER_RES_COUNT));
    CHECK(finder_health_alloc_failure_count() == 0);
    finder_health_note_alloc_failure();
    finder_health_note_alloc_failure();
    CHECK(finder_health_alloc_failure_count() == 2);
    CHECK(strcmp(finder_health_resource_name(FINDER_RES_USB_LINK), "usb_link") == 0);
    CHECK(strcmp(finder_health_resource_name(FINDER_RES_COUNT), "unknown") == 0);

    /* Recovering a previous critical failure restores readiness cleanly. */
    finder_health_set_ready(FINDER_RES_USB_LINK, true);
    finder_health_set_ready(FINDER_RES_RESPONSE_POOL, true);
    CHECK(finder_health_critical_ready());

    if (failures == 0) {
        printf("finder_health: all checks passed\n");
        return 0;
    }
    printf("finder_health: %d failure(s)\n", failures);
    return 1;
}
