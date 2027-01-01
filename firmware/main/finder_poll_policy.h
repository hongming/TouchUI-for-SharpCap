/* Phase 14R5: read-only polling cadence helpers (pure C).
 *
 * Coalesces the periodic validity status poll with a recent successful
 * overlay refresh (the overlay response already carries solve validity), while
 * keeping a bounded validity interval when overlay is off or failing. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

/* True when a poll is due: never run (last <= 0), forced, or interval elapsed.
 * Negative intervals are treated as due only on forced/never. */
bool finder_poll_due_ms(int64_t last_ms, int64_t now_ms, int64_t interval_ms,
                        bool forced);

/* Validity poll is due when neither a validity poll nor an overlay refresh
 * has supplied validity within interval_ms.  overlay_ok_ms is the time of the
 * last successful overlay response that applied a validity snapshot. */
bool finder_poll_validity_due(int64_t last_validity_ms, int64_t last_overlay_ok_ms,
                              int64_t now_ms, int64_t interval_ms);
