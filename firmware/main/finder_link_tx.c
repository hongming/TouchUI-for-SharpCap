/* Phase 14R2: USB link transmit result classification (pure logic). */
#include "finder_link_tx.h"

finder_tx_result_t finder_tx_classify(size_t offset, size_t total,
                                      bool timed_out, bool flush_ok)
{
    if (total == 0 || offset > total) {
        return FINDER_TX_ERR_ENCODE;
    }
    if (offset < total) {
        if (timed_out) {
            return offset == 0 ? FINDER_TX_ERR_TIMEOUT : FINDER_TX_ERR_PARTIAL;
        }
        return FINDER_TX_ERR_PARTIAL;
    }
    if (!flush_ok) {
        return FINDER_TX_ERR_FLUSH;
    }
    return FINDER_TX_OK;
}

bool finder_tx_should_resync(size_t offset, size_t total, bool timed_out,
                             bool flush_failed)
{
    if (offset == 0 || offset >= total) {
        return false;
    }
    return timed_out || flush_failed || offset < total;
}

const char *finder_tx_result_name(finder_tx_result_t result)
{
    switch (result) {
    case FINDER_TX_OK:
        return "ok";
    case FINDER_TX_ERR_NO_MEM:
        return "no_mem";
    case FINDER_TX_ERR_ENCODE:
        return "encode";
    case FINDER_TX_ERR_AUTH:
        return "auth";
    case FINDER_TX_ERR_PARTIAL:
        return "partial";
    case FINDER_TX_ERR_TIMEOUT:
        return "timeout";
    case FINDER_TX_ERR_FLUSH:
        return "flush";
    default:
        return "unknown";
    }
}
