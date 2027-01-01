/* Host unit tests for finder_perf ring/percentile helpers. */
#include "finder_perf.h"

#include <stdio.h>

static int failures = 0;

#define CHECK(cond) do { \
    if (!(cond)) { \
        fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
        failures++; \
    } \
} while (0)

int main(void)
{
    finder_perf_ring_t ring;
    finder_perf_ring_reset(&ring);
    uint32_t out = 0;
    CHECK(finder_perf_ring_count(&ring) == 0);
    CHECK(!finder_perf_ring_percentile(&ring, 0.5f, &out));
    CHECK(finder_perf_ring_max(&ring) == 0);
    finder_perf_ring_reset(NULL);
    finder_perf_ring_add(NULL, 10);

    /* Fill 1..100: ring keeps the last 64 samples (37..100). */
    for (uint32_t v = 1; v <= 100; v++) {
        finder_perf_ring_add(&ring, v);
    }
    CHECK(finder_perf_ring_count(&ring) == FINDER_PERF_RING_CAPACITY);
    CHECK(finder_perf_ring_max(&ring) == 100);
    CHECK(finder_perf_ring_percentile(&ring, 0.5f, &out));
    CHECK(out == 68); /* sorted 37..100: ceil(0.5*64)=32 -> 37+31 = 68 */
    CHECK(finder_perf_ring_percentile(&ring, 0.95f, &out));
    CHECK(out == 97); /* ceil(0.95*64)=61 -> 37+60 = 97 */
    CHECK(finder_perf_ring_percentile(&ring, 1.0f, &out));
    CHECK(out == 100);
    CHECK(finder_perf_ring_percentile(&ring, 0.0f, &out));
    CHECK(out == 37);

    /* Small nontrivial sample set and fractional rounding. */
    finder_perf_ring_reset(&ring);
    uint32_t values[] = {900, 100, 400, 200, 800, 300, 700, 500, 600, 1000};
    for (unsigned i = 0; i < sizeof(values) / sizeof(values[0]); i++) {
        finder_perf_ring_add(&ring, values[i]);
    }
    CHECK(finder_perf_ring_count(&ring) == 10);
    CHECK(finder_perf_ring_percentile(&ring, 0.5f, &out) && out == 500);
    CHECK(finder_perf_ring_percentile(&ring, 0.95f, &out) && out == 1000);
    CHECK(finder_perf_ring_percentile(&ring, 0.25f, &out) && out == 300);
    CHECK(finder_perf_ring_max(&ring) == 1000);

    /* NULL/fraction safety. */
    CHECK(!finder_perf_ring_percentile(NULL, 0.5f, &out));
    CHECK(!finder_perf_ring_percentile(&ring, 0.5f, NULL));
    CHECK(finder_perf_ring_count(NULL) == 0);

    if (failures == 0) {
        printf("finder_perf: all checks passed\n");
        return 0;
    }
    printf("finder_perf: %d failure(s)\n", failures);
    return 1;
}
