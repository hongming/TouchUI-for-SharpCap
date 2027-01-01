#include "finder_preview_policy.h"

#include <stdio.h>
#include <string.h>

static int failures = 0;
#define CHECK(cond) do { \
    if (!(cond)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); failures++; } \
} while (0)

int main(void)
{
    CHECK(finder_preview_renewable_status(404));
    CHECK(finder_preview_renewable_status(410));
    CHECK(!finder_preview_renewable_status(200));
    CHECK(!finder_preview_renewable_status(500));
    CHECK(finder_preview_renew_kind(200, "preview_session_expired") == FINDER_RENEW_NONE);
    CHECK(finder_preview_renew_kind(410,
          "{\"ok\":false,\"error\":{\"code\":\"preview_session_expired\"}}") == FINDER_RENEW_EXPIRED);
    CHECK(finder_preview_renew_kind(410,
          "{\"ok\":false,\"error\":{\"code\":\"preview_session_exhausted\"}}") == FINDER_RENEW_EXPIRED);
    CHECK(finder_preview_renew_kind(404,
          "{\"ok\":false,\"error\":{\"code\":\"session_not_found\"}}") == FINDER_RENEW_LOST);
    CHECK(finder_preview_renew_kind(410,
          "{\"ok\":false,\"error\":{\"code\":\"preview_not_active\"}}") == FINDER_RENEW_LOST);
    CHECK(finder_preview_renew_kind(404, "{}") == FINDER_RENEW_OTHER);
    CHECK(finder_preview_renew_kind(410, NULL) == FINDER_RENEW_OTHER);
    CHECK(strcmp(finder_preview_renew_kind_name(FINDER_RENEW_EXPIRED), "expired") == 0);
    CHECK(strcmp(finder_preview_renew_kind_name(FINDER_RENEW_LOST), "lost") == 0);
    CHECK(strcmp(finder_preview_renew_kind_name(FINDER_RENEW_OTHER), "other") == 0);
    CHECK(strcmp(finder_preview_renew_kind_name(FINDER_RENEW_NONE), "none") == 0);

    /* Renewal visible pause/recovery: repeated begin calls keep the first
     * start time; first rendered frame afterwards closes the interval once. */
    finder_renew_timing_t t;
    finder_renew_timing_init(&t);
    CHECK(!finder_renew_timing_rendered(&t, 100000));
    finder_renew_timing_begin(&t, 500000, 200000);
    finder_renew_timing_begin(&t, 900000, 200000); /* still first start/base */
    CHECK(t.pending && t.started_us == 500000 && t.pause_base_us == 200000);
    CHECK(finder_renew_timing_rendered(&t, 1250000));
    CHECK(!t.pending && t.recoveries == 1);
    CHECK(t.pause_sum_us == 1050000 && t.pause_max_us == 1050000);
    CHECK(t.recover_sum_us == 750000 && t.recover_max_us == 750000);
    CHECK(!finder_renew_timing_rendered(&t, 1300000));
    finder_renew_timing_begin(&t, 2000000, 1250000);
    CHECK(finder_renew_timing_rendered(&t, 2100000));
    CHECK(t.recoveries == 2 && t.pause_max_us == 1050000);
    CHECK(t.recover_sum_us == 850000 && t.recover_max_us == 750000);
    /* Renewal before any displayed frame: recovery measured, pause unknown. */
    finder_renew_timing_init(&t);
    finder_renew_timing_begin(&t, 100, 0);
    CHECK(finder_renew_timing_rendered(&t, 600));
    CHECK(t.pause_sum_us == 0 && t.pause_max_us == 0);
    CHECK(t.recover_sum_us == 500 && t.recoveries == 1);

    if (failures == 0) {
        printf("finder_preview_policy: all checks passed\n");
        return 0;
    }
    printf("finder_preview_policy: %d failure(s)\n", failures);
    return 1;
}
