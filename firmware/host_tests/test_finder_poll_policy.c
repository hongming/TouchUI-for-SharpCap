#include "finder_poll_policy.h"

#include <stdio.h>

static int failures = 0;
#define CHECK(cond) do { \
    if (!(cond)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); failures++; } \
} while (0)

int main(void)
{
    CHECK(finder_poll_due_ms(0, 5000, 3000, false));
    CHECK(!finder_poll_due_ms(4000, 5000, 3000, false));
    CHECK(finder_poll_due_ms(2000, 5000, 3000, false));
    CHECK(finder_poll_due_ms(4950, 5000, 3000, true));
    CHECK(finder_poll_due_ms(5000, 4999, 3000, false));
    CHECK(!finder_poll_due_ms(4000, 5000, 0, false));

    /* Overlay success supplies validity, so a separate validity poll is not
     * due until the validity interval elapses after that refresh. */
    CHECK(finder_poll_validity_due(0, 0, 5000, 3000));
    CHECK(!finder_poll_validity_due(2000, 4500, 5000, 3000));
    CHECK(finder_poll_validity_due(1000, 1500, 5000, 3000));
    /* Overlay older than validity poll never delays due time. */
    CHECK(finder_poll_validity_due(4500, 1000, 7500, 3000));
    CHECK(!finder_poll_validity_due(4500, 0, 7000, 3000));
    /* Failure of overlay (no overlay_ok_ms update) falls back to validity. */
    CHECK(finder_poll_validity_due(1000, 0, 4500, 3000));

    if (failures == 0) {
        printf("finder_poll_policy: all checks passed\n");
        return 0;
    }
    printf("finder_poll_policy: %d failure(s)\n", failures);
    return 1;
}
