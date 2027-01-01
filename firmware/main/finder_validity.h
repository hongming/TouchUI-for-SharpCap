/* Phase 14R5 (R12): board-side solve validity expiry.
 *
 * Pure C, monotonic-clock logic.  The host validity tracker still owns the
 * authoritative solve state; this module bounds how long the board may keep
 * showing a FRESH solve when host queries fail, and expires the solve at the
 * same TTL the host uses.  It never turns a stale/unknown state back to FRESH.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

typedef enum {
    FINDER_VALIDITY_NO_SOLUTION = 0,
    FINDER_VALIDITY_FRESH,
    FINDER_VALIDITY_STALE,
    FINDER_VALIDITY_UNKNOWN,
    FINDER_VALIDITY_SOLVING,
    FINDER_VALIDITY_FAILED
} finder_validity_state_t;

typedef struct {
    uint8_t state;          /* effective finder_validity_state_t */
    const char *reason;     /* static reason string when expired; else NULL */
    bool expired;           /* true when board timer changed FRESH -> STALE */
} finder_validity_result_t;

/* Evaluate the effective state.  host_state/age/anchor describe the last
 * applied host snapshot; last_host_ok_ms is the monotonic time of the last
 * successful host validity reply (0 = never).  ttl_ms/host_grace_ms <= 0
 * disable the corresponding bound (tests may use explicit positive values). */
void finder_validity_evaluate(uint8_t host_state, bool age_known,
                              float age_s, int64_t age_anchor_ms,
                              int64_t now_ms, int64_t last_host_ok_ms,
                              int64_t ttl_ms, int64_t host_grace_ms,
                              finder_validity_result_t *out);
