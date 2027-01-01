#include "finder_validity.h"

#include <stdio.h>
#include <string.h>

static int failures = 0;
#define CHECK(cond) do { \
    if (!(cond)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); failures++; } \
} while (0)

static finder_validity_result_t eval(uint8_t state, int age_known, float age_s,
                                     long long anchor, long long now,
                                     long long host_ok, long long ttl,
                                     long long grace)
{
    finder_validity_result_t r;
    finder_validity_evaluate(state, age_known != 0, age_s, anchor, now,
                             host_ok, ttl, grace, &r);
    return r;
}

int main(void)
{
    finder_validity_result_t r;
    /* Fresh within TTL and host-grace remains fresh. */
    r = eval(FINDER_VALIDITY_FRESH, 1, 10.0f, 1000, 5000, 4000, 90000, 15000);
    CHECK(r.state == FINDER_VALIDITY_FRESH);
    CHECK(!r.expired && r.reason == NULL);

    /* Board TTL expires even when no new host reply arrives. */
    r = eval(FINDER_VALIDITY_FRESH, 1, 10.0f, 1000, 1000 + 90000, 1000, 90000, 15000);
    CHECK(r.state == FINDER_VALIDITY_STALE);
    CHECK(r.expired);
    CHECK(r.reason != NULL && strcmp(r.reason, "validity_timeout") == 0);

    /* Anchored host age + board elapsed reaches TTL. */
    r = eval(FINDER_VALIDITY_FRESH, 1, 85.0f, 1000, 1000 + 5000, 1000 + 5000, 90000, 15000);
    CHECK(r.state == FINDER_VALIDITY_STALE);
    CHECK(r.expired);
    CHECK(strcmp(r.reason, "validity_timeout") == 0);

    /* Host validation silence expires before the host TTL. */
    r = eval(FINDER_VALIDITY_FRESH, 1, 1.0f, 0, 20000, 5000, 90000, 15000);
    CHECK(r.state == FINDER_VALIDITY_STALE);
    CHECK(r.expired);
    CHECK(strcmp(r.reason, "host_validation_unavailable") == 0);

    /* Missing age cannot keep a solve fresh. */
    r = eval(FINDER_VALIDITY_FRESH, 0, 0.0f, 0, 500, 500, 90000, 15000);
    CHECK(r.state == FINDER_VALIDITY_STALE);
    CHECK(r.expired);
    CHECK(strcmp(r.reason, "validity_age_unknown") == 0);

    /* Negative/NaN age cannot keep a solve fresh. */
    r = eval(FINDER_VALIDITY_FRESH, 1, -1.0f, 0, 500, 500, 90000, 15000);
    CHECK(r.state == FINDER_VALIDITY_STALE && r.expired);
    r = eval(FINDER_VALIDITY_FRESH, 1, 0.0f / 0.0f, 0, 500, 500, 90000, 15000);
    CHECK(r.state == FINDER_VALIDITY_STALE && r.expired);

    /* Non-fresh states are never turned fresh or rewritten. */
    uint8_t states[] = {
        FINDER_VALIDITY_NO_SOLUTION, FINDER_VALIDITY_STALE,
        FINDER_VALIDITY_UNKNOWN, FINDER_VALIDITY_SOLVING,
        FINDER_VALIDITY_FAILED
    };
    for (size_t i = 0; i < sizeof(states) / sizeof(states[0]); i++) {
        r = eval(states[i], 1, 0.0f, 0, 500, 500, 90000, 15000);
        CHECK(r.state == states[i]);
        CHECK(!r.expired && r.reason == NULL);
    }

    /* Invalid arguments are safe. */
    finder_validity_evaluate(FINDER_VALIDITY_FRESH, true, 0.0f, 0, 0, 0,
                             90000, 15000, NULL);

    if (failures == 0) {
        printf("finder_validity: all checks passed\n");
        return 0;
    }
    printf("finder_validity: %d failure(s)\n", failures);
    return 1;
}
