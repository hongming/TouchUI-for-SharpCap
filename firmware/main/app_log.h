/* TouchUI Finder — logging conventions.
 *
 * Tags:
 *   finder       application lifecycle / state messages
 *   finder.link  USB link protocol and pairing state
 *   finder.ui    touch gestures and zoom/pan interactions
 *   finder.pv    preview session, frame cadence and decode failures
 *   finder.perf  opt-in aggregate performance diagnostics (default off)
 *
 * FINDER_LOGD() calls are verbose diagnostics compiled out by default and
 * enabled with CONFIG_TOUCHUI_FINDER_VERBOSE_LOGS.
 *
 * Logging policy: never pass secrets, pairing codes, HMAC tags, session
 * tokens or full request/response bodies to any log call.  Status codes,
 * short error text and sanitized identifiers only.
 */
#pragma once

#include "esp_log.h"
#include "sdkconfig.h"

#define FINDER_TAG_APP     "finder"
#define FINDER_TAG_LINK    "finder.link"
#define FINDER_TAG_UI      "finder.ui"
#define FINDER_TAG_PREVIEW "finder.pv"
#define FINDER_TAG_PERF    "finder.perf"

#if defined(CONFIG_TOUCHUI_FINDER_VERBOSE_LOGS) && CONFIG_TOUCHUI_FINDER_VERBOSE_LOGS
#define FINDER_VERBOSE_LOGS_ENABLED 1
#define FINDER_LOGD(tag, fmt, ...) ESP_LOGI(tag, fmt, ##__VA_ARGS__)
#else
#define FINDER_VERBOSE_LOGS_ENABLED 0
#define FINDER_LOGD(tag, fmt, ...) do { } while (0)
#endif
