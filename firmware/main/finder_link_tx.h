/* Phase 14R2: USB link transmit result classification (pure logic). */
#pragma once

#include <stdbool.h>
#include <stddef.h>

typedef enum {
    FINDER_TX_OK = 0,
    FINDER_TX_ERR_NO_MEM,
    FINDER_TX_ERR_ENCODE,
    FINDER_TX_ERR_AUTH,
    FINDER_TX_ERR_PARTIAL,
    FINDER_TX_ERR_TIMEOUT,
    FINDER_TX_ERR_FLUSH,
} finder_tx_result_t;

/* Classify a completed/aborted send attempt.  A deadline that fires after
 * some bytes were queued is PARTIAL; before any byte it is TIMEOUT. */
finder_tx_result_t finder_tx_classify(size_t offset, size_t total,
                                      bool timed_out, bool flush_ok);

/* A failed attempt that queued only part of the frame (no terminating 0)
 * needs a resync delimiter before the next frame. */
bool finder_tx_should_resync(size_t offset, size_t total, bool timed_out,
                             bool flush_failed);

const char *finder_tx_result_name(finder_tx_result_t result);
