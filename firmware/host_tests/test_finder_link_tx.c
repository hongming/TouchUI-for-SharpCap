/* Host unit tests for Phase 14R2 USB transmit classification. */
#include "finder_link_tx.h"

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
    /* No progress before deadline is an immediate timeout. */
    CHECK(finder_tx_classify(0, 100, true, false) == FINDER_TX_ERR_TIMEOUT);
    CHECK(!finder_tx_should_resync(0, 100, true, false));
    /* Slow progress hitting the total deadline is a partial send. */
    CHECK(finder_tx_classify(1, 100, true, false) == FINDER_TX_ERR_PARTIAL);
    CHECK(finder_tx_classify(50, 100, true, false) == FINDER_TX_ERR_PARTIAL);
    CHECK(finder_tx_should_resync(1, 100, true, false));
    CHECK(finder_tx_should_resync(50, 100, true, false));
    /* All bytes queued but final flush failed: report flush failure; the
     * terminating delimiter was queued, so no extra resync delimiter. */
    CHECK(finder_tx_classify(100, 100, false, false) == FINDER_TX_ERR_FLUSH);
    CHECK(!finder_tx_should_resync(100, 100, false, true));
    CHECK(finder_tx_classify(100, 100, false, true) == FINDER_TX_OK);
    /* Flush failed before all bytes were queued: partial + resync. */
    CHECK(finder_tx_classify(40, 100, false, false) == FINDER_TX_ERR_PARTIAL);
    CHECK(finder_tx_should_resync(40, 100, false, true));
    /* Invalid/overflow values never report success. */
    CHECK(finder_tx_classify(0, 0, false, true) == FINDER_TX_ERR_ENCODE);
    CHECK(finder_tx_classify(101, 100, false, true) == FINDER_TX_ERR_ENCODE);
    /* Names are stable for logs and never contain secret material. */
    CHECK(strcmp(finder_tx_result_name(FINDER_TX_OK), "ok") == 0);
    CHECK(strcmp(finder_tx_result_name(FINDER_TX_ERR_NO_MEM), "no_mem") == 0);
    CHECK(strcmp(finder_tx_result_name(FINDER_TX_ERR_ENCODE), "encode") == 0);
    CHECK(strcmp(finder_tx_result_name(FINDER_TX_ERR_AUTH), "auth") == 0);
    CHECK(strcmp(finder_tx_result_name(FINDER_TX_ERR_PARTIAL), "partial") == 0);
    CHECK(strcmp(finder_tx_result_name(FINDER_TX_ERR_TIMEOUT), "timeout") == 0);
    CHECK(strcmp(finder_tx_result_name(FINDER_TX_ERR_FLUSH), "flush") == 0);
    CHECK(strcmp(finder_tx_result_name((finder_tx_result_t)99), "unknown") == 0);

    if (failures == 0) {
        printf("finder_link_tx: all checks passed\n");
        return 0;
    }
    printf("finder_link_tx: %d failure(s)\n", failures);
    return 1;
}
