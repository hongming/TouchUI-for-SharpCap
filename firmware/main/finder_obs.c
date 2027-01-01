/* Phase 15R4 SIM-only observability implementation (pure C).
 * Phase 15R4A-5: per-event boot/link/op generations, per-round operation
 * alias, render dedupe (counters only for identical repeated state),
 * overwrite/loss/truncation accounting and an incremental export into an
 * in-memory receiver.  All storage is static; no allocation, no NVS, no
 * logging.  The default build (FINDER_SIM_STOP_ENABLED == 0) compiles only
 * no-op stubs (no ring, no counters, no export). */
#include "finder_obs.h"
#include "finder_config.h"
#include <string.h>

#if FINDER_SIM_STOP_ENABLED

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

/* Phase 15R4A-5 lock model.  Record paths (link task, STOP worker, LVGL
 * tick) take ONE short non-blocking critical section (spin lock; on the
 * device the caller's core interrupts are disabled while held) that only
 * copies fixed-size data: no JSON formatting, no I/O, no allocation.
 * Snapshot/export readers serialise on a separate reader lock and hold the
 * spin lock only for a fixed-size memcpy of the snapshot; the JSON is
 * formatted after both are released, so writers are never queued behind
 * formatting or output.  Static storage only. */
#if defined(ESP_PLATFORM)
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"
static portMUX_TYPE s_obs_mux = portMUX_INITIALIZER_UNLOCKED;
static void obs_exit(void) { taskEXIT_CRITICAL(&s_obs_mux); }
/* 15R4A-6: the SIM-only record paths call obs_enter() before touching the
 * ring; it was missing here, so an ESP_PLATFORM SIM build failed to compile. */
static void obs_enter(void) { taskENTER_CRITICAL(&s_obs_mux); }
static StaticSemaphore_t s_obs_reader_storage;
static SemaphoreHandle_t s_obs_reader = NULL;
static bool s_obs_reader_ready = false;
static bool obs_reader_init(void)
{
    if (!s_obs_reader_ready) {
        s_obs_reader = xSemaphoreCreateMutexStatic(&s_obs_reader_storage);
        s_obs_reader_ready = (s_obs_reader != NULL);
    }
    return s_obs_reader_ready;
}
#define OBS_READER_TAKE() (obs_reader_init() && \
    xSemaphoreTake(s_obs_reader, pdMS_TO_TICKS(2)) == pdTRUE)
#define OBS_READER_GIVE() xSemaphoreGive(s_obs_reader)
#elif defined(__GNUC__) || defined(__clang__)
static volatile int s_obs_mux = 0;
static void obs_enter(void)
{
    while (__sync_lock_test_and_set(&s_obs_mux, 1)) {
    }
}
static void obs_exit(void) { __sync_lock_release(&s_obs_mux); }
#define OBS_READER_TAKE() true
#define OBS_READER_GIVE() ((void)0)
#else
#warning "finder_obs: no atomic spin lock on this compiler; writes are not serialised"
static void obs_enter(void) {}
static void obs_exit(void) {}
#define OBS_READER_TAKE() true
#define OBS_READER_GIVE() ((void)0)
#endif

static finder_obs_counters_t s_obs;
static finder_obs_event_t s_ring[FINDER_OBS_RING_CAPACITY];
static uint32_t s_obs_seq = 0;
/* Cumulative ring overwrites across boots of the image (writer-side; the
 * per-boot s_obs.dropped_events restarts at each boot). */

/* Writer-side state (under the spin lock). */
static uint32_t s_obs_boot_alias = 0;
static uint32_t s_boot_counter = 0;
static uint32_t s_op_counter = 0;
static char s_op_cur_alias[FINDER_OBS_ALIAS_MAX];
static uint32_t s_op_cur_generation = 0;
/* link generation published by usb_link.c (atomic uint32 store) */
static volatile uint32_t s_obs_link_gen = 0;
/* UI render dedupe state */
static bool s_render_valid = false;
static uint32_t s_render_code = 0;
static uint32_t s_render_repeat = 0;
static int64_t s_render_first_ms = 0;

/* ---- operation history (written under the spin lock): per-operation
 * event counts plus the seq of the first event of the operation that has
 * not been exported yet (0 = none pending), so export can account for
 * events that left the ring unexported per operation. */
typedef struct {
    uint32_t op_generation;
    char op_alias[FINDER_OBS_ALIAS_MAX];
    uint32_t events;
    uint32_t pending_from_seq;
    uint32_t last_unexported;     /* export scratch: last reported unexported */
} obs_hist_t;
static obs_hist_t s_hist[FINDER_OBS_HIST_MAX];
static uint32_t s_hist_n = 0;
static uint32_t s_hist_overflow = 0;

/* ---- export (reader-side) state: only the export/summary readers touch
 * these, serialised by the reader lock.  Cumulative counters across boots:
 *   s_exp_dropped_total : ring overwrites folded at boot changes
 *   s_exp_lost_total    : unexported events gaps (missing before export)
 *   s_exp_trunc_total   : events that did not fit the receiver
 *   s_exp_exported_total: events written to receivers
 * The writer holds per-boot s_obs.dropped_events / s_obs.export_truncations /
 * s_obs.exported_events; export publishes its reader-side totals to those
 * counters after each call so the summary shows the same numbers. */
typedef struct {
    uint32_t op_generation;
    char op_alias[FINDER_OBS_ALIAS_MAX];
    uint32_t exported;        /* events of this op exported in this session */
    uint32_t max_index;       /* highest exported event_index of this op */
} obs_exphist_t;
static obs_exphist_t s_exphist[FINDER_OBS_HIST_MAX];
static uint32_t s_exphist_n = 0;
static uint32_t s_exp_boot_alias = 0;
static uint32_t s_exp_last_seq = 0;        /* cumulative exported index */
static uint32_t s_exp_seq_offset = 0;      /* added to this boot's seq */
static uint32_t s_exp_lost_total = 0;      /* cumulative unexported gaps */
static uint32_t s_exp_lost_pending = 0;    /* boot-change losses not yet published */
static uint32_t s_exp_trunc_total = 0;     /* cumulative receiver truncation */
static uint32_t s_exp_exported_total = 0;
static uint32_t s_exp_skipped_total = 0;
static bool s_exp_reset_flag = false;
static uint32_t s_boot_session = 0;
static uint32_t s_exp_boot_events = 0;   /* current-boot events exported (incremental) */
static uint32_t s_ops_reported = 0;      /* ops_unexported last published */
/* Sequence gaps already published by a marker of the current boot (per-boot
 * seq): [gap_first, gap_last] inclusive.  Markers are emitted exactly once
 * per gap, so a receiver that misses one export never sees the gap twice. */
#define FINDER_OBS_GAP_MAX 8u
static uint32_t s_gap_first[FINDER_OBS_GAP_MAX];
static uint32_t s_gap_last[FINDER_OBS_GAP_MAX];
static uint32_t s_gap_n = 0;

/* ---- boot/session state machine (reader lock held) ---------------------
 * cumulative index = per-boot seq + s_exp_seq_offset; every boot's seq space
 * is retired in order (once), so exported indexes never repeat.
 *
 * The CURRENT session (s_change_published_base, cursor, gap ranges, per-boot
 * counters) is changed only by obs_publish_change_locked(), which renders a
 * boot change that is pending (s_change_pending).  A boot change never
 * touches the current base, the cursor or the gap ranges directly; it only
 * records s_change_* in obs_boot_change_reader().  Either the change
 * replaces a session a previous export already rendered (s_change_prior_session:
 * boot_lost / export_dropped / reset_detected records), or it arrived in the
 * same session before that boot was ever rendered (no records: its late
 * events appear as one export_gap).  Extra boots that are replaced before
 * anything renders them are folded into the pending record (seq spaces
 * retire in order; their overwrites/drops are accounted once).
 *
 * A boot replaced before any export rendered anything it emitted (session-
 * opening boots, or folded pre-session boots) is retired silently at the next
 * publish: its seq space and overwrites are accounted, never reported.
 */
/* Pending boot-change record: a boot change (init/reset) is published by
 * the summary or the next export, whichever calls render first.  Recording
 * the change does not touch the ring, so the new boot's events are never
 * displaced by a synthetic record. */
/* volatile: these flags are written by the boot-change path and read later
 * by the exporting reader; keeping them in memory also stops the 8-bit
 * 0/1 loads from being merged with unrelated constant stores by the
 * compiler (observed on the host build). */
static volatile uint32_t s_change_pending = 0;   /* replacement not yet published */
static volatile uint32_t s_change_published = 0; /* published, boot record not yet out */
static bool s_change_prior_session = false;  /* pending change replaces an exported boot */
static uint32_t s_change_prev_seq = 0;
static uint32_t s_change_prev_alias = 0;
static uint32_t s_change_seq_base = 0;     /* cumulative index base for the new boot */
static uint32_t s_change_dropped_gap = 0;  /* previous-boot overwrites not reported */
static uint32_t s_change_extra_seq = 0;    /* folded boots: seq space */
static uint32_t s_change_extra_drop = 0;   /* folded boots: overwrites */
static uint32_t s_change_unreported_drop = 0; /* overwrites of retired pre-session boots */
static uint32_t s_change_dropped_total = 0;
static uint32_t s_prev_dropped = 0;           /* dropped_total at last session start */
static bool s_trunc_marker_pending = false;  /* truncated, fence not yet sent */
static uint32_t s_prev_lost = 0;
static uint32_t s_prev_exported = 0;
static uint32_t s_pub_boot_seq = 0;           /* seq of the boot under the session */
static uint32_t s_pub_boot_drop = 0;          /* its unreported overwrites */

static void hist_clear(void)
{
    memset(s_hist, 0, sizeof(s_hist));
    s_hist_n = 0;
    s_hist_overflow = 0;
}

static uint32_t mix32(uint32_t x)
{
    x ^= x >> 16;
    x *= 0x7feb352du;
    x ^= x >> 15;
    x *= 0x846ca68bu;
    x ^= x >> 16;
    return x;
}

void finder_obs_copy_alias(char out[FINDER_OBS_ALIAS_MAX], const char *in)
{
    if (out == NULL) {
        return;
    }
    size_t o = 0;
    if (in != NULL) {
        for (size_t i = 0; in[i] != '\0' && o + 1 < FINDER_OBS_ALIAS_MAX; i++) {
            unsigned char c = (unsigned char)in[i];
            bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                      (c >= '0' && c <= '9') || c == '_' || c == '-' ||
                      c == '.';
            out[o++] = ok ? (char)c : '_';
        }
    }
    out[o] = '\0';
}

static void copy_text(char *dst, size_t cap, const char *src, bool alias)
{
    if (dst == NULL || cap == 0) {
        return;
    }
    size_t o = 0;
    if (src != NULL) {
        for (size_t i = 0; src[i] != '\0' && o + 1 < cap; i++) {
            unsigned char c = (unsigned char)src[i];
            if (alias) {
                bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                          (c >= '0' && c <= '9') || c == '_' || c == '-' ||
                          c == '.';
                dst[o++] = ok ? (char)c : '_';
            } else {
                dst[o++] = (c >= 0x20 && c < 0x7F && c != '"' && c != '\\')
                               ? (char)c : '_';
            }
        }
    }
    dst[o] = '\0';
}

static const char *source_name(uint8_t source)
{
    switch (source) {
    case FINDER_OBS_SRC_BSP: return "bsp";
    case FINDER_OBS_SRC_TOUCH_SM: return "touch_sm";
    case FINDER_OBS_SRC_STOP_TRIGGER: return "stop_trigger";
    case FINDER_OBS_SRC_STOP_TASK: return "stop_task";
    case FINDER_OBS_SRC_LINK_RX: return "link_rx";
    case FINDER_OBS_SRC_UI: return "ui";
    case FINDER_OBS_SRC_HEARTBEAT: return "heartbeat";
    case FINDER_OBS_SRC_SYSTEM: return "system";
    case FINDER_OBS_SRC_CAPTURE: return "capture";
    case FINDER_OBS_SRC_GATEWAY: return "gateway";
    case FINDER_OBS_SRC_DISPATCH: return "dispatch";
    case FINDER_OBS_SRC_MOUNT: return "mount";
    case FINDER_OBS_SRC_CAP: return "cap";
    default: return "unknown";
    }
}

static const char *mode_name(uint8_t mode)
{
    return mode == FINDER_OBS_MODE_SNAPSHOT ? "snapshot" : "realtime";
}

static const char *state_label(int state)
{
    switch (state) {
    case 1: return "requested";
    case 2: return "accepted";
    case 3: return "stopped";
    case 4: return "unconfirmed";
    case 5: return "unavailable";
    default: return "idle";
    }
}

static void hist_find_or_add_locked(uint32_t op_gen, const char *alias, uint32_t seq)
{
    if (op_gen == 0) {
        return;
    }
    for (uint32_t i = 0; i < s_hist_n; i++) {
        if (s_hist[i].op_generation == op_gen) {
            s_hist[i].events++;
            if (s_hist[i].pending_from_seq == 0) {
                s_hist[i].pending_from_seq = seq;
            }
            return;
        }
    }
    if (s_hist_n >= FINDER_OBS_HIST_MAX) {
        memmove(&s_hist[0], &s_hist[1],
                sizeof(s_hist[0]) * (FINDER_OBS_HIST_MAX - 1));
        s_hist_n = FINDER_OBS_HIST_MAX - 1;
        s_hist_overflow++;
    }
    obs_hist_t *h = &s_hist[s_hist_n++];
    memset(h, 0, sizeof(*h));
    h->op_generation = op_gen;
    copy_text(h->op_alias, sizeof(h->op_alias), alias, true);
    h->events = 1;
    h->pending_from_seq = seq;
}

/* Raw ring append (called under the spin lock).  Every event gets the next
 * per-boot index (seq); markers (mode == SNAPSHOT) are export-side records
 * of loss and never count as observed events.
 *
 * s_obs.dropped_events counts ring overwrites in the current boot;
 * s_obs.exported_dropped is the count already reported by an export of this
 * boot.  At a boot change the reader folds the unexported remainder into
 * its own cumulative overwrite total. */
static void raw_record_locked(finder_obs_source_t source, const char *op_alias,
                              const char *event, int64_t monotonic_ms,
                              const char *result, const char *reason,
                              uint8_t mode, uint32_t op_gen)
{
    s_obs.local_events++;
    uint32_t slot = s_obs.ring_next % FINDER_OBS_RING_CAPACITY;
    if (s_obs.ring_count >= FINDER_OBS_RING_CAPACITY) {
        s_obs.dropped_events++;
    } else {
        s_obs.ring_count++;
    }
    finder_obs_event_t *ev = &s_ring[slot];
    memset(ev, 0, sizeof(*ev));
    ev->seq = ++s_obs_seq;
    ev->monotonic_ms = monotonic_ms;
    ev->source = (uint8_t)source;
    ev->boot_alias = s_obs.boot_alias;
    ev->link_generation = s_obs_link_gen;
    ev->op_generation = op_gen;
    ev->mode = mode;
    copy_text(ev->op_alias, sizeof(ev->op_alias), op_alias, true);
    copy_text(ev->event, sizeof(ev->event), event, true);
    copy_text(ev->result, sizeof(ev->result), result, true);
    copy_text(ev->reason, sizeof(ev->reason), reason, true);
    s_obs.ring_next = (s_obs.ring_next + 1) % FINDER_OBS_RING_CAPACITY;
    if (mode != FINDER_OBS_MODE_SNAPSHOT) {
        hist_find_or_add_locked(op_gen, ev->op_alias, ev->seq);
    }
}

/* boot_apply_locked: writer-side install of a new boot (under the spin
 * lock).  A boot change is bookkept by the caller afterwards through
 * obs_boot_change_reader(). */
static void boot_apply_locked(const char *build_id, uint32_t boot_reason,
                              int64_t now_ms, uint32_t boot_alias)
{
    memset(&s_obs, 0, sizeof(s_obs));
    memset(s_ring, 0, sizeof(s_ring));
    s_obs_seq = 0;
    copy_text(s_obs.build_id, sizeof(s_obs.build_id), build_id, true);
    s_obs.boot_reason = boot_reason;
    s_obs.boot_ms_override = now_ms > 0 ? (uint32_t)now_ms : 0;
    s_obs.boot_alias = boot_alias ? boot_alias : 1u;
    s_obs_boot_alias = s_obs.boot_alias;
    s_obs.exported_dropped = 0;
    s_op_cur_alias[0] = '\0';
    s_op_cur_generation = 0;
    s_render_valid = false;
    s_render_code = 0;
    s_render_repeat = 0;
    s_render_first_ms = 0;
    hist_clear();
    raw_record_locked(FINDER_OBS_SRC_SYSTEM, "boot", "obs_init", now_ms, "ok",
                      "boot", FINDER_OBS_MODE_REALTIME, 0);
}

/* Render a pending boot change (reader lock held; called by the summary and
 * export readers before they render).  A boot change is known from the
 * hardware (init/reset re-runs app_main, all RAM is reinitialised), not
 * inferred from counters.  It never touches the ring.
 *
 * State: s_change_seq_base is the cumulative base the next boot gets.  A boot change of a
 * published session is pending (s_change_pending) until rendered here.
 * Session 1 is the first boot seen by an export; after it renders, every
 * replacement is session 2, 3, ... */
static void obs_publish_change_locked(void)
{
    /* s_change_pending / s_change_published: 1 = a pending change waits to
     * be rendered / the current session's boot was published */
    if (s_change_pending != 0) {
        uint32_t exported_s = s_exp_exported_total - s_prev_exported;
        uint32_t lost_s = s_exp_lost_total - s_prev_lost;
        bool quiet_skip = s_change_extra_seq > 0 && exported_s == 0 && lost_s == 0;
        s_change_pending = 0;
        s_change_published = 1;
        if (s_change_prior_session && !quiet_skip) {
            uint32_t reported = exported_s + lost_s +
                                (s_change_dropped_total - s_prev_dropped);
            uint32_t total_drop = s_pub_boot_drop + s_change_extra_drop;
            uint32_t gap = total_drop > reported ? total_drop - reported : 0;
            uint32_t delivered_of_boot = exported_s > s_change_prev_seq
                                             ? s_change_prev_seq
                                             : exported_s;
            s_exp_lost_pending = s_change_prev_seq - delivered_of_boot;
            s_change_dropped_total += s_change_extra_drop + gap;
            s_change_dropped_gap = gap;
            s_gap_n = 0;
            s_trunc_marker_pending = false;
            s_boot_session++;
            memset(s_exphist, 0, sizeof(s_exphist));
            s_exphist_n = 0;
            s_exp_reset_flag = true;
        } else {
            s_change_dropped_total += s_pub_boot_drop + s_change_extra_drop;
            s_change_dropped_gap = 0;
        }
        s_change_prior_session = false;
        s_change_extra_seq = 0;
        s_change_extra_drop = 0;
        s_change_prev_seq = 0;
    } else if (s_boot_session == 0) {
        s_change_dropped_total += s_change_unreported_drop;
    }
    s_change_unreported_drop = 0;
    if (s_boot_session == 0) {
        /* the first render opens session 1 after every retired seq space
         * (nothing of those boots was ever exported) */
        s_boot_session = 1;
        s_change_published = 1;
        s_exp_reset_flag = true;
        s_exp_last_seq = s_change_seq_base;
    }
    s_exp_seq_offset = s_change_seq_base;
    s_exp_boot_alias = s_obs.boot_alias;
    s_pub_boot_seq = 0;
    s_pub_boot_drop = 0;
    s_exp_boot_events = 0;
    s_ops_reported = 0;
    s_prev_lost = s_exp_lost_total;
    s_prev_exported = s_exp_exported_total;
    s_prev_dropped = s_change_dropped_total;
}

/* Reader-side bookkeeping for a boot change (reader lock held; called from
 * finder_obs_init / finder_obs_reset only: on the device before other
 * tasks exist, in host tests single-threaded).  It never changes the
 * published session (base, cursor, gap ranges); it only records the
 * pending change that the next obs_publish_change_locked() renders. */
static void obs_boot_change_reader(uint32_t prev_seq, uint32_t prev_dropped,
                                   bool real_change, uint32_t prev_boot_alias)
{
    uint32_t bs;
    (void)prev_boot_alias;
    if (!real_change) {
        return;
    }
    bs = s_boot_session;
    if (bs == 0) {
        /* No session yet: retire the seq space of the boot that never
         * opened a session.  Its overwrites (and those of older retired
         * boots) are accounted when session 1 opens: before that no export
         * could have reported them. */
        s_exp_seq_offset += prev_seq;
        s_change_unreported_drop += prev_dropped;
        s_change_seq_base = s_exp_seq_offset;
        return;
    }
    s_change_seq_base += prev_seq;
    /* Only one flag decides: the boot was published as the session.  The
     * pending change of an earlier boot is folded into this one. */
    if (s_change_published == 0) {
        s_change_extra_seq += prev_seq;
        s_change_extra_drop += prev_dropped;
        return;
    }
    /* A boot of the published session is replaced: its whole seq space is
     * lost now (the unexported part is reported by boot_lost when the
     * replacement is rendered, the exported part stays exported). */
    s_exp_lost_total += prev_seq;
    s_pub_boot_seq = prev_seq;
    s_pub_boot_drop = prev_dropped;
    s_change_pending = 1;
    s_change_prior_session = true;
    s_change_prev_seq = prev_seq;
    s_change_prev_alias = s_exp_boot_alias;
    s_change_published = 0;           /* the new boot's record is not out yet */
}

void finder_obs_init(const char *build_id, uint32_t boot_reason, int64_t now_ms)
{
    /* A new boot gets a fresh boot alias valid for this round only.  The
     * alias is derived from the boot inputs and a boot counter (no RNG
     * needed before the system RNG is up); on the device this runs first in
     * app_main before other tasks exist.  Host tests re-init at will. */
    bool reader_ok = OBS_READER_TAKE();
    obs_enter();
    s_boot_counter++;
    uint32_t alias = mix32(0x9e3779b9u ^ (uint32_t)boot_reason ^
                           (uint32_t)now_ms ^ (s_boot_counter * 0x85ebca6bu));
    if (alias == 0) {
        alias = 1;
    }
    uint32_t prev_boot_existed = s_obs.boot_alias;
    uint32_t prev_seq = s_obs_seq;
    /* overwrites of the previous boot that no export ever accounted for */
    uint32_t prev_unexported_dropped =
        s_obs.dropped_events > s_obs.exported_dropped
            ? s_obs.dropped_events - s_obs.exported_dropped : 0;
    boot_apply_locked(build_id, boot_reason, now_ms, alias);
    obs_exit();
    if (reader_ok) {
        obs_boot_change_reader(prev_seq, prev_unexported_dropped,
                               prev_boot_existed != 0, prev_boot_existed);
        OBS_READER_GIVE();
    }
}

void finder_obs_reset(void)
{
    /* A reset keeps the seq space retired like a new boot: the reader
     * advances its offset by the events already emitted in this boot. */
    bool reader_ok = OBS_READER_TAKE();
    uint32_t prev_seq, prev_boot, extra_dropped;
    obs_enter();
    prev_boot = s_obs.boot_alias;
    prev_seq = s_obs_seq;
    extra_dropped = s_obs.dropped_events > s_obs.exported_dropped
                        ? s_obs.dropped_events - s_obs.exported_dropped : 0;
    memset(&s_obs, 0, sizeof(s_obs));
    memset(s_ring, 0, sizeof(s_ring));
    s_obs_seq = 0;
    s_obs_boot_alias = 0;
    s_op_cur_alias[0] = '\0';
    s_op_cur_generation = 0;
    s_render_valid = false;
    hist_clear();
    obs_exit();
    if (reader_ok) {
        if (prev_boot != 0) {
            obs_boot_change_reader(prev_seq, extra_dropped, true, prev_boot);
            s_trunc_marker_pending = false;   /* a closed boot emits no fences */
        }
        OBS_READER_GIVE();
    }
}

void finder_obs_set_boot(uint32_t boot_reason, int64_t now_ms)
{
    obs_enter();
    s_obs.boot_reason = boot_reason;
    s_obs.boot_ms_override = now_ms > 0 ? (uint32_t)now_ms : 0;
    obs_exit();
}

uint32_t finder_obs_boot_reason(void)
{
    return s_obs.boot_reason;
}

uint32_t finder_obs_boot_alias(void)
{
    return s_obs_boot_alias;
}

void finder_obs_set_link_generation(uint32_t generation)
{
    s_obs_link_gen = generation;
}

const char *finder_obs_op_alias(void)
{
    return s_op_cur_alias;
}

void finder_obs_op_alias_snapshot(char out[FINDER_OBS_ALIAS_MAX], uint32_t *generation)
{
    obs_enter();
    copy_text(out, FINDER_OBS_ALIAS_MAX, s_op_cur_alias, true);
    if (generation != NULL) {
        *generation = s_op_cur_generation;
    }
    obs_exit();
}

void finder_obs_op_begin(const char *op_alias, uint32_t generation)
{
    obs_enter();
    s_op_counter++;
    if (op_alias != NULL && op_alias[0] != '\0') {
        copy_text(s_op_cur_alias, sizeof(s_op_cur_alias), op_alias, true);
    } else {
        /* "op" + up to 6 decimal digits, formatted without stdio */
        char digits[8];
        int nd = 0;
        uint32_t v = s_op_counter;
        do {
            digits[nd++] = (char)('0' + (int)(v % 10u));
            v /= 10u;
        } while (v != 0 && nd < 6);
        s_op_cur_alias[0] = 'o';
        s_op_cur_alias[1] = 'p';
        for (int k = 0; k < nd; k++) {
            s_op_cur_alias[2 + k] = digits[nd - 1 - k];
        }
        s_op_cur_alias[2 + nd] = '\0';
    }
    s_op_cur_generation = generation;
    s_obs.last_op_generation = generation;
    copy_text(s_obs.last_op_alias, sizeof(s_obs.last_op_alias), s_op_cur_alias, true);
    obs_exit();
}

bool finder_obs_event(finder_obs_source_t source, const char *op_alias,
                      const char *event, int64_t monotonic_ms,
                      const char *result, const char *reason)
{
    obs_enter();
    uint32_t gen = s_op_cur_generation;
    const char *alias = (op_alias != NULL && op_alias[0] != '\0')
                            ? op_alias : (char *)s_op_cur_alias;
    raw_record_locked(source, alias, event, monotonic_ms, result, reason,
                      FINDER_OBS_MODE_REALTIME, gen);
    obs_exit();
    return true;
}

uint32_t finder_obs_count(void)
{
    obs_enter();
    uint32_t n = s_obs.ring_count;
    obs_exit();
    return n;
}

bool finder_obs_get(uint32_t index, finder_obs_event_t *out)
{
    if (out == NULL) {
        return false;
    }
    obs_enter();
    bool ok = false;
    if (index < s_obs.ring_count) {
        uint32_t start = (s_obs.ring_next + FINDER_OBS_RING_CAPACITY -
                          s_obs.ring_count) % FINDER_OBS_RING_CAPACITY;
        *out = s_ring[(start + index) % FINDER_OBS_RING_CAPACITY];
        ok = true;
    }
    obs_exit();
    return ok;
}

/* Returns a read-only view of the counters struct.  It is updated in place
 * by writers; callers that need a consistent copy use the summary/export. */
const finder_obs_counters_t *finder_obs_counters(void)
{
    return &s_obs;
}

void finder_obs_note_touch_sample(uint8_t points, bool read_error, bool press,
                                  bool release)
{
    obs_enter();
    s_obs.touch_samples++;
    if (read_error) {
        s_obs.touch_read_errors++;
    }
    if (points > s_obs.touch_max_points) {
        s_obs.touch_max_points = points;
    }
    if (press) {
        s_obs.touch_press_edges++;
    }
    if (release) {
        s_obs.touch_release_edges++;
    }
    obs_exit();
}

void finder_obs_note_touch_lost(void)
{
    obs_enter();
    s_obs.lost_samples++;
    obs_exit();
}

/* Phase 15R4A-5: identical repeated render states only update counters.
 * A state transition records one ui_render/<state> event; the close of the
 * previous state (if it repeated) records a ui_render/marker event with the
 * repeat count encoded as x<0..4> or x5+ (no stdio under the lock). */
void finder_obs_note_ui_render(bool visible, bool hit, bool suppressed,
                               finder_obs_source_t source, const char *reason,
                               int64_t monotonic_ms)
{
    obs_enter();
    s_obs.render_calls++;
    const char *res = !visible ? "hidden" : (suppressed ? "suppressed" :
                                            (hit ? "hit" : "miss"));
    const char *why = reason != NULL ? reason : "";
    /* state code: flags + the first four sanitised reason characters */
    uint32_t rcode = (visible ? 1u : 0u) | (hit ? 2u : 0u) |
                     (suppressed ? 4u : 0u);
    for (unsigned k = 0; k < 4 && why[k] != '\0'; k++) {
        unsigned char c = (unsigned char)why[k];
        bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                  (c >= '0' && c <= '9');
        rcode |= (uint32_t)(ok ? c : (unsigned char)'_') << (8 + 8 * k);
    }
    if (s_render_valid && rcode == s_render_code) {
        s_render_repeat++;
        s_obs.render_skipped++;
        obs_exit();
        return;
    }
    if (s_render_valid) {
        char rep[8];
        rep[0] = 'x';
        if (s_render_repeat >= 5) {
            rep[1] = '5';
            rep[2] = '+';
            rep[3] = '\0';
        } else {
            rep[1] = (char)('0' + (int)s_render_repeat);
            rep[2] = '\0';
        }
        raw_record_locked(FINDER_OBS_SRC_UI, "ui_stop", "ui_render",
                          s_render_first_ms, "marker", rep,
                          FINDER_OBS_MODE_REALTIME, 0);
    }
    s_render_valid = true;
    s_render_code = rcode;
    s_render_repeat = 0;
    s_render_first_ms = monotonic_ms;
    s_obs.render_state_changes++;
    raw_record_locked(source, "ui_stop", "ui_render", monotonic_ms, res, why,
                      FINDER_OBS_MODE_REALTIME, 0);
    obs_exit();
}

void finder_obs_note_stop_press(int press_result, uint32_t generation,
                                int64_t monotonic_ms)
{
    static const char *names[] = {
        "ignored", "wake_only", "not_ready", "unavailable",
        "already_active", "started",
    };
    const char *name = (press_result >= 0 && press_result < 6)
                           ? names[press_result] : "unknown";
    obs_enter();
    if (press_result == 5) {           /* FINDER_STOP_PRESS_STARTED */
        s_obs.stop_press_accepted++;
        s_obs.stop_registered++;
    } else if (press_result == 4) {    /* ALREADY_ACTIVE */
        s_obs.stop_press_merged++;
    } else {
        s_obs.stop_press_rejected++;
    }
    /* The generation is kept on the event: a merged press carries the
     * in-flight generation, an admitted one its own new generation. */
    uint32_t gen = generation != 0 ? generation : s_op_cur_generation;
    raw_record_locked(FINDER_OBS_SRC_STOP_TRIGGER, s_op_cur_alias, "press",
                      monotonic_ms, name, "", FINDER_OBS_MODE_REALTIME, gen);
    obs_exit();
}

void finder_obs_note_stop_sent(int64_t monotonic_ms)
{
    obs_enter();
    s_obs.stop_sent++;
    raw_record_locked(FINDER_OBS_SRC_STOP_TASK, s_op_cur_alias, "sent",
                      monotonic_ms, "ok", "", FINDER_OBS_MODE_REALTIME,
                      s_op_cur_generation);
    obs_exit();
}

void finder_obs_note_stop_send_failed(const char *reason, int64_t monotonic_ms)
{
    obs_enter();
    s_obs.stop_send_failed++;
    raw_record_locked(FINDER_OBS_SRC_STOP_TASK, s_op_cur_alias, "send_failed",
                      monotonic_ms, "failed", reason, FINDER_OBS_MODE_REALTIME,
                      s_op_cur_generation);
    obs_exit();
}

void finder_obs_note_stop_resp(bool matched, const char *reason,
                               int64_t monotonic_ms)
{
    obs_enter();
    if (matched) {
        s_obs.stop_resp_matched++;
    } else {
        s_obs.stop_resp_rejected++;
    }
    raw_record_locked(FINDER_OBS_SRC_LINK_RX, s_op_cur_alias, "resp_uplink",
                      monotonic_ms, matched ? "matched" : "rejected", reason,
                      FINDER_OBS_MODE_REALTIME, s_op_cur_generation);
    obs_exit();
}

void finder_obs_note_stop_final(int state, const char *reason,
                                int64_t monotonic_ms)
{
    obs_enter();
    if (state >= 0 && state < 8) {
        s_obs.stop_final_states[state]++;
    }
    if (reason != NULL && strcmp(reason, "timeout") == 0) {
        s_obs.stop_timeout_commits++;
    }
    raw_record_locked(FINDER_OBS_SRC_LINK_RX, s_op_cur_alias, "final",
                      monotonic_ms, state_label(state), reason,
                      FINDER_OBS_MODE_REALTIME, s_op_cur_generation);
    obs_exit();
}

void finder_obs_note_ui_commit(int state, uint32_t generation,
                               int64_t monotonic_ms)
{
    obs_enter();
    s_obs.ui_commits++;
    /* The generation the committed refresh observed is kept on the event. */
    uint32_t gen = generation != 0 ? generation : s_op_cur_generation;
    raw_record_locked(FINDER_OBS_SRC_UI, s_op_cur_alias, "ui_commit",
                      monotonic_ms, state_label(state), "",
                      FINDER_OBS_MODE_REALTIME, gen);
    obs_exit();
}

/* ---- formatting helpers (never called under the spin lock) ------------- */
typedef struct {
    char *out;
    size_t cap;
    size_t used;
    bool full;
} obs_buf_t;

static void bputf(obs_buf_t *b, const char *fmt, ...)
{
    if (b->full || b->used >= b->cap) {
        b->full = true;
        return;
    }
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(b->out + b->used, b->cap - b->used, fmt, ap);
    va_end(ap);
    if (n < 0 || (size_t)n >= b->cap - b->used) {
        b->full = true;
        return;
    }
    b->used += (size_t)n;
}

/* Append formatted text to the document buffer; returns bytes appended, or
 * 0 when the text does not fit (nothing appended, buffer marked full). */
static size_t put_raw(obs_buf_t *b, const char *fmt, ...)
{
    if (b->full || b->used >= b->cap) {
        b->full = true;
        return 0;
    }
    size_t avail = b->cap - b->used;
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(b->out + b->used, avail, fmt, ap);
    va_end(ap);
    if (n < 0 || (size_t)n >= avail) {
        b->full = true;
        return 0;
    }
    b->used += (size_t)n;
    return (size_t)n;
}

static void bput_event(obs_buf_t *b, const finder_obs_event_t *ev, uint32_t seq_offset)
{
    /* event_index (key "seq") = per-boot seq + export seq_offset: strictly
     * increasing across boots of the image (a later boot never reuses an
     * exported index) */
    bputf(b, "{\"seq\":%lu,\"boot_alias\":%lu,\"link_generation\":%lu,"
             "\"op_alias\":\"%s\",\"op_generation\":%lu,"
             "\"ms\":%lld,\"src\":\"%s\",\"mode\":\"%s\","
             "\"event\":\"%s\",\"result\":\"%s\",\"reason\":\"%s\"}",
          (unsigned long)(ev->seq + seq_offset), (unsigned long)ev->boot_alias,
          (unsigned long)ev->link_generation, ev->op_alias,
          (unsigned long)ev->op_generation,
          (long long)ev->monotonic_ms, source_name(ev->source),
          mode_name(ev->mode), ev->event, ev->result, ev->reason);
}

/* ---- overview snapshot for export/summary (copy under the spin lock;
 * format outside) -------------------------------------------------------- */
typedef struct {
    finder_obs_counters_t counters;
    finder_obs_event_t events[FINDER_OBS_RING_CAPACITY];
    uint32_t event_count;
    uint32_t seq_total;          /* per-boot seq counter */
    uint32_t boot_alias;
    uint32_t link_gen;
    uint32_t op_gen;
    char op_alias[FINDER_OBS_ALIAS_MAX];
    obs_hist_t hist[FINDER_OBS_HIST_MAX];
    uint32_t hist_n;
    uint32_t hist_overflow;
} obs_snap_t;

static obs_snap_t s_snap;   /* static: snapshot readers serialise on the reader lock */

static void snap_take(obs_snap_t *s)
{
    obs_enter();
    memset(s, 0, sizeof(*s));
    s->counters = s_obs;
    s->event_count = s_obs.ring_count;
    uint32_t start = (s_obs.ring_next + FINDER_OBS_RING_CAPACITY -
                      s_obs.ring_count) % FINDER_OBS_RING_CAPACITY;
    for (uint32_t i = 0; i < s->event_count; i++) {
        s->events[i] = s_ring[(start + i) % FINDER_OBS_RING_CAPACITY];
    }
    s->seq_total = s_obs_seq;
    s->boot_alias = s_obs.boot_alias;
    s->link_gen = s_obs_link_gen;
    s->op_gen = s_op_cur_generation;
    copy_text(s->op_alias, sizeof(s->op_alias), s_op_cur_alias, true);
    memcpy(s->hist, s_hist, sizeof(s->hist));
    s->hist_n = s_hist_n;
    s->hist_overflow = s_hist_overflow;
    obs_exit();
}

/* exported == true: the event was delivered to a receiver (incremental);
 * the highest delivered index is the checkpoint: later events of the op are
 * accounted as exported if their index is not above it.  A snapshot call
 * (exported == false) delivers without moving the incremental cursor. */
static void exphist_add(uint32_t op_gen, const char *alias, uint32_t index, bool exported)
{
    for (uint32_t i = 0; i < s_exphist_n; i++) {
        if (s_exphist[i].op_generation == op_gen &&
            strcmp(s_exphist[i].op_alias, alias) == 0) {
            if (exported) {
                s_exphist[i].exported++;
                if (index > s_exphist[i].max_index) {
                    s_exphist[i].max_index = index;
                }
            }
            return;
        }
    }
    if (s_exphist_n >= FINDER_OBS_HIST_MAX) {
        memmove(&s_exphist[0], &s_exphist[1],
                sizeof(s_exphist[0]) * (FINDER_OBS_HIST_MAX - 1));
        s_exphist_n = FINDER_OBS_HIST_MAX - 1;
    }
    obs_exphist_t *e = &s_exphist[s_exphist_n++];
    memset(e, 0, sizeof(*e));
    e->op_generation = op_gen;
    copy_text(e->op_alias, sizeof(e->op_alias), alias, true);
    e->exported = 1;
    e->max_index = exported ? index : 0;
}

/* Phase 15R4A-5 incremental export into an in-memory receiver.
 *
 * Fields: event_index (key "seq") = per-boot seq + s_exp_seq_offset (strictly
 * increasing across boots of the image, never reused).  Loss and truncation
 * are reported as cumulative "exp" counters and as marker events when an
 * incremental export skips events that were never exported:
 *   - export_gap : value = events lost before any export (gap range given)
 *   - truncated  : cumulative truncated count (receiver too small / failed)
 *   - overwritten: cumulative dropped counters (ring_overwrite/cycle_dropped).
 * The reader holds all export bookkeeping; writers hold per-boot s_obs
 * counters only; the snapshot copies both under the spin lock. */
/* Phase 15R4A-5: one marker record (seq 0) for the truncation fence.  Kept
 * out of line; appended to the document being built.  Returns bytes added
 * (0 when the document can no longer hold it). */
static size_t put_fence_marker(obs_buf_t *b, const obs_snap_t *s, uint32_t first_index,
                               uint32_t last_index, uint32_t trunc_total)
{
    return put_raw(b, "{\"seq\":0,\"marker\":\"truncated\",\"boot_alias\":%lu,"
                      "\"link_generation\":%lu,\"op_alias\":\"obs\","
                      "\"op_generation\":%lu,\"event\":\"export_truncated\","
                      "\"result\":\"receiver_full\",\"value\":0,"
                      "\"truncated_total\":%lu,\"first_seq\":%lu,"
                      "\"last_seq\":%lu,"
                      "\"fence_first_seq\":%lu,\"fence_last_seq\":%lu}",
                  (unsigned long)s->boot_alias, (unsigned long)s->link_gen,
                  (unsigned long)s->op_gen, (unsigned long)trunc_total,
                  (unsigned long)first_index, (unsigned long)last_index,
                  (unsigned long)first_index, (unsigned long)last_index);
}

/* Index (cumulative) of the k-th (0-based) event in the pending list that
 * belongs to the operation, or UINT32_MAX when the list has fewer.  The
 * pending list is in index order, so a binary search over k works. */
static uint32_t idx_of_kth_event(const finder_obs_event_t *evs, uint32_t n,
                                 uint32_t op_gen, const char *alias, uint32_t k,
                                 uint32_t off)
{
    uint32_t seen = 0;
    for (uint32_t i = 0; i < n; i++) {
        if (evs[i].op_generation == op_gen && strcmp(evs[i].op_alias, alias) == 0) {
            if (seen == k) {
                return evs[i].seq + off;
            }
            seen++;
        }
    }
    return 0xFFFFFFFFu;
}

/* Phase 15R4A-5 controlled export into an in-memory receiver.
 *
 * "seq" of every exported event is its event_index: per-boot seq +
 * s_exp_seq_offset (retired seq spaces are never reused).  incremental=true
 * writes only events not yet exported, bounded by the ring and the receiver;
 * incremental=false is a bounded snapshot of the whole current ring (does
 * not advance the export cursor).  Loss, overwrite and truncation are always
 * reported: in the "exp" counters, in the per-op "unexported" count and as
 * marker events (event_index 0, never counted as events):
 *   export_gap       one marker per sequence gap, emitted exactly once, with
 *                    gap_first_seq/gap_last_seq and value = lost in the gap
 *   boot_lost        previous boot(s) replaced before their events were
 *                    exported (prev_boot_alias, prev_session, value = seqs)
 *   export_dropped   previous-boot ring overwrites not reported before
 *   export_truncated events that did not fit this receiver (a fence plus
 *                    the marker that reported them)
 * Readers serialise on the reader lock; the ring/counters are copied under
 * the short spin lock (no formatting or output while it is held).
 *
 * The export is split into small stages (each a separate function): the
 * frame holds the per-call state, the document builder, and the reader-side
 * state changes that are committed only when the complete document fits. */
typedef struct {
    obs_buf_t b;
    const finder_obs_export_buf_t *out;
    obs_snap_t *snap;
    bool incremental;
    bool first;             /* next marker/event needs no comma */
    uint32_t off;           /* cumulative index offset of snap->events */
    uint32_t cum_dropped;
    uint32_t skip;          /* events already exported (incremental) */
    uint32_t pending;       /* events to render in this call */
    uint32_t rec_exported;
    uint32_t rec_truncated;
    bool fence_pending;     /* truncation fence still to emit */
    /* per-call reader state changes (committed only on a complete document) */
    uint32_t pub_lost_delta;     /* export_gap losses published by this call */
    uint32_t drop_delta;         /* dropped_total increment of this call */
    uint32_t lost_add;           /* final lost_total increment of this call */
    uint32_t new_gap_firsts[FINDER_OBS_GAP_MAX];
    uint32_t new_gap_lasts[FINDER_OBS_GAP_MAX];
    uint32_t new_gap_n;
    uint32_t dropped_gap_total;
    uint8_t clipped_gap[FINDER_OBS_GAP_MAX]; /* pre-call range saved */
    uint32_t clipped_first[FINDER_OBS_GAP_MAX];
    uint32_t clipped_last[FINDER_OBS_GAP_MAX];
    uint32_t clip_n;
    bool fence_emitted;
    uint32_t fence_ga, fence_gb;
    uint32_t loop_prev;          /* gap analysis base: cursor before this call */
    bool gaps_allowed;
    bool fence_take;             /* failed call: the fence is consumed */
    uint32_t fence_take_ga, fence_take_gb;
    uint32_t ops_unexported_next;
    /* pre-call rollback copy */
    uint32_t lost_total_before;
    uint32_t lost_pending_before;
    bool reset_before;
    bool trunc_before;
    bool clip_saved;
    uint32_t fence_first_index, fence_last_index;
    uint32_t gap_first_save[FINDER_OBS_GAP_MAX];
    uint32_t gap_last_save[FINDER_OBS_GAP_MAX];
    uint32_t gap_n_save;
    /* per-op scratch: s_snap.hist[].last_unexported as of the call start */
    uint32_t hist_unexp_save[FINDER_OBS_HIST_MAX];
    uint32_t hist_unexp_next[FINDER_OBS_HIST_MAX];
} obs_exp_t;

/* cumulative index of the newest stored event (the boot's seq total when
 * the ring is empty) */
static uint32_t obs_top_index(const obs_snap_t *s, uint32_t off)
{
    if (s->event_count > 0) {
        return s->events[s->event_count - 1].seq + off;
    }
    return s->seq_total + off;
}

static void exp_sep(obs_exp_t *e)
{
    if (!e->first) {
        bputf(&e->b, ",");
    }
    e->first = false;
}

static void obs_exp_fence(obs_exp_t *e);
static void obs_exp_gaps(obs_exp_t *e);
static void obs_exp_events(obs_exp_t *e);
static void obs_gap_push(uint32_t ga, uint32_t gb);
static void obs_gap_push_commit(obs_exp_t *e);
static void obs_exp_fence_commit(obs_exp_t *e);
static void obs_truncated_marker(obs_exp_t *e);
static void obs_exp_ops(obs_exp_t *e);
static void obs_exp_counters(obs_exp_t *e);

static bool obs_exp_begin(obs_exp_t *e, finder_obs_export_buf_t *out, size_t out_len,
                          bool incremental, int64_t now_ms, obs_snap_t *s)
{
    memset(e, 0, sizeof(*e));
    e->out = out;
    e->snap = s;
    e->incremental = incremental;
    e->first = true;
    e->off = s_exp_seq_offset;
    e->cum_dropped = s_change_dropped_total;
    if (incremental) {
        uint32_t k = 0;
        while (k < s->event_count) {
            if (s->events[k].seq + e->off <= s_exp_last_seq) {
                k++;
            } else {
                break;
            }
        }
        e->skip = k;
    }
    e->pending = s->event_count - e->skip;
    e->loop_prev = s_exp_last_seq;
    e->gaps_allowed = true;
    e->fence_take = false;
    if (incremental && s_trunc_marker_pending) {
        e->fence_pending = true;
        e->gaps_allowed = false;   /* the fence covers the hole above the cursor */
        e->fence_take = true;      /* a failed call consumes it too */
        e->fence_take_ga = s_exp_last_seq + 1u;
        e->fence_take_gb = obs_top_index(s, e->off);
    }
    e->lost_total_before = s_exp_lost_total;
    e->lost_pending_before = s_exp_lost_pending;
    e->reset_before = s_exp_reset_flag;   /* caller sets the document's flag */
    e->trunc_before = s_trunc_marker_pending;
    e->gap_n_save = s_gap_n;
    for (uint32_t k = 0; k < FINDER_OBS_GAP_MAX; k++) {
        e->gap_first_save[k] = s_gap_first[k];
        e->gap_last_save[k] = s_gap_last[k];
    }
    for (uint32_t k = 0; k < FINDER_OBS_HIST_MAX; k++) {
        e->hist_unexp_save[k] = s->hist[k].last_unexported;
    }
    size_t cap = out_len;
    if (cap > sizeof(out->text)) {
        cap = sizeof(out->text);
    }
    e->b.out = out->text;
    e->b.cap = cap;
    e->b.used = 0;
    e->b.full = cap < 64;
    uint32_t total = s->seq_total + e->off;
    bputf(&e->b, "{\"type\":\"finder_obs_export\",\"v\":1,\"incremental\":%s,"
                 "\"build\":\"%s\",\"boot_reason\":%lu,\"boot_ms\":%lu,"
                 "\"now_ms\":%lld,\"boot_alias\":%lu,\"session\":%lu,"
                 "\"reset_detected\":%s,\"link_generation\":%lu,"
                 "\"op_alias\":\"%s\",\"op_generation\":%lu,"
                 "\"ring_cap\":%u,\"events_total\":%lu,\"ring_events\":%lu,"
                 "\"events\":[",
          incremental ? "true" : "false", s->counters.build_id,
          (unsigned long)s->counters.boot_reason,
          (unsigned long)s->counters.boot_ms_override, (long long)now_ms,
          (unsigned long)s->boot_alias, (unsigned long)s_boot_session,
          e->reset_before ? "true" : "false", (unsigned long)s->link_gen,
          s->op_alias, (unsigned long)s->op_gen,
          (unsigned)FINDER_OBS_RING_CAPACITY,
          (unsigned long)total, (unsigned long)s->event_count);
    return true;
}

/* boot_lost / export_dropped records of a pending session replacement */
static void obs_exp_session_markers(obs_exp_t *e)
{
    const obs_snap_t *s = e->snap;
    if (e->reset_before) {
        uint32_t lost = (s_boot_session > 1) ? s_exp_lost_pending : 0u;
        if (lost > 0) {
            exp_sep(e);
            bputf(&e->b, "{\"seq\":0,\"marker\":\"lost\",\"boot_alias\":%lu,"
                         "\"link_generation\":%lu,\"op_alias\":\"obs\","
                         "\"op_generation\":%lu,\"event\":\"boot_lost\","
                         "\"result\":\"events_lost\",\"value\":%lu,"
                         "\"prev_boot_alias\":%lu,\"prev_session\":%lu,"
                         "\"lost_total\":%lu,\"dropped_total\":%lu}",
                  (unsigned long)s->boot_alias, (unsigned long)s->link_gen,
                  (unsigned long)s->op_gen, (unsigned long)lost,
                  (unsigned long)s_change_prev_alias,
                  (unsigned long)(s_boot_session - 1),
                  (unsigned long)(s_exp_lost_total + s_exp_lost_pending),
                  (unsigned long)e->cum_dropped);
        }
    }
    uint32_t dropped_gap = (s_boot_session > 1) ? s_change_dropped_gap : 0u;
    if (dropped_gap > 0) {
        exp_sep(e);
        bputf(&e->b, "{\"seq\":0,\"marker\":\"dropped\",\"boot_alias\":%lu,"
                     "\"link_generation\":%lu,\"op_alias\":\"obs\","
                     "\"op_generation\":%lu,\"event\":\"export_dropped\","
                     "\"result\":\"ring_overwrite\",\"value\":%lu,"
                     "\"prev_boot_alias\":%lu,\"dropped_total\":%lu}",
              (unsigned long)s->boot_alias, (unsigned long)s->link_gen,
              (unsigned long)s->op_gen, (unsigned long)dropped_gap,
              (unsigned long)s_change_prev_alias, (unsigned long)e->cum_dropped);
    }
}



static void obs_gap_push(uint32_t ga, uint32_t gb);
/* Truncation fence: an earlier call truncated events that are no longer in
 * the ring.  Fence them once with a marker spanning every index after the
 * last exported one up to the newest stored seq (the boot's seq total when
 * the ring is empty).  Truncated events stay "truncated", never "lost". */
static void obs_exp_fence(obs_exp_t *e)
{
    if (!e->fence_pending) {
        return;
    }
    const obs_snap_t *s = e->snap;
    /* indexes never accepted by any receiver: after the last delivered
     * event of this call up to the newest stored event (the boot's seq
     * total when the ring is empty).  Already cumulative, never re-based. */
    uint32_t ga = s_exp_last_seq + 1u;
    uint32_t gb = s_exp_last_seq;   /* empty range unless indexes were missed */
    uint32_t top = obs_top_index(s, e->off);
    e->fence_pending = false;       /* one fence per truncation report */
    /* fence past the delivered range when this call truncated something or
     * indexes above the cursor exist; otherwise ga .. ga-1 (empty range) */
    if (e->rec_truncated != 0) {
        gb = top;                   /* this call truncated something */
    } else if (top >= ga) {
        gb = top;                   /* indexes above the cursor exist */
    }
    obs_buf_t tb = e->b;
    bool tfirst = e->first;
    exp_sep(e);
    size_t n0 = put_fence_marker(&e->b, s, ga, gb, s_exp_trunc_total);
    if (n0 == 0) {
        e->b = tb;
        e->first = tfirst;
        /* the fence does not fit: keep the range out of the gap analysis of
         * this call; if the document completes without it the range is only
         * remembered (never reported as an unexplained gap) */
        e->gaps_allowed = false;
        if (e->new_gap_n < FINDER_OBS_GAP_MAX) {
            e->new_gap_firsts[e->new_gap_n] = ga;
            e->new_gap_lasts[e->new_gap_n] = gb;
            e->new_gap_n++;
        }
        e->fence_emitted = true;    /* no marker in the document */
        e->fence_ga = ga;
        e->fence_gb = gb;
        return;
    }
    e->fence_emitted = true;
    e->fence_ga = ga;
    e->fence_gb = gb;
}

/* Apply the truncation fence of a committed document: older published ranges
 * are clipped to the part below the fence, the fenced range is remembered
 * (never reported again as a gap) and the fence is no longer pending. */
static void obs_exp_fence_commit(obs_exp_t *e)
{
    if (!e->fence_emitted) {
        return;
    }
    e->clip_n = 0;
    for (uint32_t k = 0; k < s_gap_n; k++) {
        if (s_gap_last[k] >= e->fence_ga) {
            if (e->clip_n < FINDER_OBS_GAP_MAX) {
                e->clipped_gap[e->clip_n] = 1;
                e->clipped_first[e->clip_n] = s_gap_first[k];
                e->clipped_last[e->clip_n] = s_gap_last[k];
                e->clip_n++;
            }
            s_gap_last[k] = e->fence_ga - 1u;
            if (s_gap_last[k] < s_gap_first[k]) {
                s_gap_first[k] = 1u;
                s_gap_last[k] = 0u;
            }
        }
    }
    s_trunc_marker_pending = false;
    obs_gap_push(e->fence_ga, e->fence_gb);
}

/* remember a published [gap_first, gap_last] inclusive range */
static void obs_gap_push(uint32_t ga, uint32_t gb)
{
    if (s_gap_n + 1u >= FINDER_OBS_GAP_MAX) {
        memmove(&s_gap_first[0], &s_gap_first[1],
                sizeof(s_gap_first[0]) * (FINDER_OBS_GAP_MAX - 1));
        memmove(&s_gap_last[0], &s_gap_last[1],
                sizeof(s_gap_last[0]) * (FINDER_OBS_GAP_MAX - 1));
        s_gap_n = FINDER_OBS_GAP_MAX - 1u;
    }
    s_gap_first[s_gap_n] = ga;
    s_gap_last[s_gap_n] = gb;
    s_gap_n++;
}

static bool range_covered(uint32_t ga, uint32_t gb)
{
    for (uint32_t k = 0; k < s_gap_n; k++) {
        if (s_gap_first[k] <= ga && s_gap_last[k] >= gb) {
            return true;
        }
    }
    return false;
}

/* Sequence gaps: indexes never stored in the ring (overwritten before any
 * export) and not yet published by a marker.  One marker per gap, emitted
 * once; the ranges are remembered at commit so a later call never reports
 * them twice. */
static void obs_exp_gaps(obs_exp_t *e)
{
    const obs_snap_t *s = e->snap;
    if (!e->incremental || e->pending == 0) {
        return;
    }
    if (!e->gaps_allowed) {
        return;               /* the fence describes the hole once */
    }
    uint32_t prev = e->loop_prev;
    for (uint32_t i = 0; i < s->event_count && !e->b.full; i++) {
        uint32_t g = s->events[i].seq + e->off;
        if (g <= prev + 1) {
            prev = g;
            continue;
        }
        uint32_t ga = prev + 1;
        uint32_t gb = g - 1;
        bool covered = range_covered(ga, gb);
        if (!covered) {
            /* trim indexes already published by an overlapping marker */
            for (uint32_t k = 0; k < s_gap_n; k++) {
                if (s_gap_first[k] <= gb && s_gap_last[k] >= ga) {
                    ga = s_gap_last[k] >= gb ? gb + 1 : s_gap_last[k] + 1;
                }
            }
        }
        if (!covered && (int64_t)gb - (int64_t)ga >= 0) {
            uint32_t cnt = gb - ga + 1;
            uint32_t lb = s_exp_lost_total + e->pub_lost_delta + s_exp_lost_pending;
            exp_sep(e);
            bputf(&e->b, "{\"seq\":0,\"marker\":\"lost\",\"boot_alias\":%lu,"
                         "\"link_generation\":%lu,\"op_alias\":\"obs\","
                         "\"op_generation\":%lu,\"event\":\"export_gap\","
                         "\"result\":\"events_lost\",\"value\":%lu,"
                         "\"lost_total\":%lu,\"dropped_total\":%lu,"
                         "\"gap_first_seq\":%lu,\"gap_last_seq\":%lu}",
                  (unsigned long)s->boot_alias, (unsigned long)s->link_gen,
                  (unsigned long)s->op_gen, (unsigned long)cnt,
                  (unsigned long)(lb + cnt), (unsigned long)e->cum_dropped,
                  (unsigned long)ga, (unsigned long)gb);
            if (!e->b.full) {
                e->pub_lost_delta += cnt;
                if (e->new_gap_n < FINDER_OBS_GAP_MAX) {
                    e->new_gap_firsts[e->new_gap_n] = ga;
                    e->new_gap_lasts[e->new_gap_n] = gb;
                    e->new_gap_n++;
                }
            }
        }
        prev = g;
    }
}

static void obs_gap_push_commit(obs_exp_t *e)
{
    for (uint32_t k = 0; k < e->new_gap_n; k++) {
        obs_gap_push(e->new_gap_firsts[k], e->new_gap_lasts[k]);
    }
}

/* Mark a delivered event: the export cursor is the last index delivered
 * (even when the receiver ran full in the middle of this document), so the
 * truncated event is never accepted as delivered by a later call. */
static void add_exported(uint32_t index)
{
    if (index > s_exp_last_seq) {
        s_exp_last_seq = index;
    }
}

/* The cursor is the highest delivered index: the last delivered event of
 * an arrival-ordered run holds it.  A dedicated helper keeps the delivered
 * range handling in one place. */
static void deliver_range(const obs_snap_t *s, uint32_t skip, uint32_t count, uint32_t off)
{
    if (count == 0u) {
        return;
    }
    add_exported(s->events[skip + count - 1u].seq + off);
}

/* events (fixed-size copy + printf, spin lock not held) */
static void obs_exp_events(obs_exp_t *e)
{
    const obs_snap_t *s = e->snap;
    for (uint32_t k = 0; k < e->pending; k++) {
        const finder_obs_event_t *ev = &s->events[e->skip + k];
        obs_buf_t before = e->b;
        bool bfirst = e->first;
        exp_sep(e);
        bput_event(&e->b, ev, e->off);
        if (e->b.full) {
            e->b = before;
            e->first = bfirst;
            break;
        }
        e->rec_exported++;
    }
    if (e->incremental && e->rec_exported > 0) {
        /* the cursor moves over every event delivered, also when the
         * receiver ran full after them in the middle of this document */
        deliver_range(s, e->skip, e->rec_exported, e->off);
    }
}

static void obs_truncated_marker(obs_exp_t *e)
{
    const obs_snap_t *s = e->snap;
    uint32_t t_total = s_exp_trunc_total + e->rec_truncated;
    uint32_t t_first = s->events[e->skip + e->rec_exported].seq + e->off;
    uint32_t t_last = s->events[s->event_count - 1].seq + e->off;
    obs_buf_t before = e->b;
    bool bfirst = e->first;
    exp_sep(e);
    bputf(&e->b, "{\"seq\":0,\"marker\":\"truncated\",\"boot_alias\":%lu,"
                 "\"link_generation\":%lu,\"op_alias\":\"obs\","
                 "\"op_generation\":%lu,\"event\":\"export_truncated\","
                 "\"result\":\"receiver_full\",\"value\":%lu,"
                 "\"truncated_total\":%lu,\"first_seq\":%lu,"
                 "\"last_seq\":%lu}",
          (unsigned long)s->boot_alias, (unsigned long)s->link_gen,
          (unsigned long)s->op_gen, (unsigned long)e->rec_truncated,
          (unsigned long)t_total, (unsigned long)t_first, (unsigned long)t_last);
    if (e->b.full) {
        e->b = before;   /* the marker does not fit: counted and fenced later */
        e->first = bfirst;
    }
}

/* Trailer: per-call figures, live counters snapshot, per-op export state */
static void obs_exp_trailer(obs_exp_t *e)
{
    const obs_snap_t *s = e->snap;
    uint32_t new_last = e->rec_exported
                            ? s->events[e->skip + e->rec_exported - 1].seq + e->off
                            : s_exp_last_seq;
    uint32_t first_seq = s->event_count ? s->events[0].seq + e->off : 0;
    uint32_t new_first = e->rec_exported ? s->events[e->skip].seq + e->off : 0;
    uint32_t truncated = s_exp_trunc_total + e->rec_truncated;
    bputf(&e->b, "],\"first_seq\":%lu,\"last_seq\":%lu,\"new_first_seq\":%lu,"
                 "\"new_last_seq\":%lu,\"lost_events\":%lu,"
                 "\"dropped_events\":%lu,\"skipped_events\":%lu,"
                 "\"exported_events\":%lu,\"truncated_events\":%lu,"
                 "\"lock_busy\":%lu,",
          (unsigned long)first_seq,
          (unsigned long)(s->event_count ? s->events[s->event_count - 1].seq + e->off : 0),
          (unsigned long)new_first, (unsigned long)new_last,
          (unsigned long)(s_exp_lost_total + e->pub_lost_delta + s_exp_lost_pending),
          (unsigned long)e->cum_dropped,
          (unsigned long)(s_exp_skipped_total + e->skip),
          (unsigned long)(s_exp_exported_total + e->rec_exported),
          (unsigned long)truncated,
          (unsigned long)s->counters.lock_busy);
    obs_exp_counters(e);
    obs_exp_ops(e);
}

static void obs_exp_counters(obs_exp_t *e)
{
    const obs_snap_t *s = e->snap;
    const finder_obs_counters_t *c = &s->counters;
    bputf(&e->b, "\"counters\":{"
                 "\"touch_samples\":%lu,\"touch_read_errors\":%lu,"
                 "\"touch_press_edges\":%lu,\"touch_release_edges\":%lu,"
                 "\"touch_max_points\":%lu,\"press_accepted\":%lu,"
                 "\"press_merged\":%lu,\"press_rejected\":%lu,"
                 "\"stop_sent\":%lu,\"stop_send_failed\":%lu,"
                 "\"resp_matched\":%lu,\"resp_rejected\":%lu,"
                 "\"timeout_commits\":%lu,\"ui_render\":%lu,"
                 "\"ui_render_skipped\":%lu,\"ui_render_states\":%lu,"
                 "\"ui_commits\":%lu,"
                 "\"final\":[%lu,%lu,%lu,%lu,%lu,%lu],\"ops\":[",
          (unsigned long)c->touch_samples,
          (unsigned long)c->touch_read_errors,
          (unsigned long)c->touch_press_edges,
          (unsigned long)c->touch_release_edges,
          (unsigned long)c->touch_max_points,
          (unsigned long)c->stop_press_accepted,
          (unsigned long)c->stop_press_merged,
          (unsigned long)c->stop_press_rejected,
          (unsigned long)c->stop_sent,
          (unsigned long)c->stop_send_failed,
          (unsigned long)c->stop_resp_matched,
          (unsigned long)c->stop_resp_rejected,
          (unsigned long)c->stop_timeout_commits,
          (unsigned long)c->render_calls,
          (unsigned long)c->render_skipped,
          (unsigned long)c->render_state_changes,
          (unsigned long)c->ui_commits,
          (unsigned long)c->stop_final_states[1],
          (unsigned long)c->stop_final_states[2],
          (unsigned long)c->stop_final_states[3],
          (unsigned long)c->stop_final_states[4],
          (unsigned long)c->stop_final_states[5],
          (unsigned long)c->stop_final_states[0]);
}

/* Per-op accounting: exported = events of the op at or before the highest
 * exported index of the op; the rest were dropped before export */
static void obs_exp_ops(obs_exp_t *e)
{
    obs_snap_t *s = e->snap;
    bool op_first = true;
    uint32_t ops_unexported_total = 0;
    uint32_t ops_changed = 0;
    for (uint32_t i = 0; i < s->hist_n && !e->b.full; i++) {
        obs_hist_t *h = &s->hist[i];
        if (h->events == 0 || h->op_generation == 0) {
            continue;
        }
        uint32_t max_index = 0;
        for (uint32_t k = 0; k < s_exphist_n; k++) {
            if (s_exphist[k].op_generation == h->op_generation &&
                strcmp(s_exphist[k].op_alias, h->op_alias) == 0) {
                max_index = s_exphist[k].max_index;
                break;
            }
        }
        for (uint32_t k = 0; k < e->rec_exported; k++) {
            const finder_obs_event_t *ev = &s->events[e->skip + k];
            if (ev->op_generation == h->op_generation &&
                strcmp(ev->op_alias, h->op_alias) == 0 &&
                ev->seq + e->off > max_index) {
                max_index = ev->seq + e->off;
            }
        }
        uint32_t exp_total = 0;
        uint32_t unexported = 0;
        if (max_index == 0) {
            unexported = h->events;   /* nothing of the op exported */
        } else if (h->pending_from_seq == 0 ||
                   h->pending_from_seq + e->off > max_index) {
            uint32_t lo = 0, hi = h->events;
            while (lo < hi) {
                uint32_t mid = (lo + hi) / 2;
                if (idx_of_kth_event(&s->events[e->skip], e->rec_exported,
                                     h->op_generation, h->op_alias, mid,
                                     e->off) <= max_index) {
                    lo = mid + 1;
                } else {
                    hi = mid;
                }
            }
            exp_total = lo;
            unexported = h->events - lo;
        } else {
            exp_total = h->events;
            unexported = 0;
        }
        ops_unexported_total += unexported;
        if (e->hist_unexp_save[i] != unexported) {
            ops_changed++;
        }
        e->hist_unexp_next[i] = unexported;
        bputf(&e->b, "%s{\"op_generation\":%lu,\"op_alias\":\"%s\","
                     "\"events\":%lu,\"exported\":%lu,\"unexported\":%lu}",
              op_first ? "" : ",", (unsigned long)h->op_generation,
              h->op_alias, (unsigned long)h->events,
              (unsigned long)exp_total, (unsigned long)unexported);
        op_first = false;
    }
    if (s->hist_overflow > 0) {
        ops_unexported_total += s->hist_overflow;
    }
    bputf(&e->b, "],\"ops_overflow\":%lu},\"exp\":{\"exported\":%lu,"
                 "\"truncated\":%lu,\"export_skipped\":%lu,\"lost\":%lu,"
                 "\"cycle_dropped\":%lu,\"cycle_truncated\":%lu,"
                 "\"ring_overwrite\":%lu,\"op_unexported\":%lu,"
                 "\"boot_events\":%lu,\"ops_changed\":%lu}}",
          (unsigned long)s->hist_overflow,
          (unsigned long)(s_exp_exported_total + e->rec_exported),
          (unsigned long)(s_exp_trunc_total + e->rec_truncated),
          (unsigned long)(s_exp_skipped_total + e->skip),
          (unsigned long)(s_exp_lost_total + e->pub_lost_delta + s_exp_lost_pending),
          (unsigned long)s->counters.dropped_events,
          (unsigned long)(s_exp_trunc_total + e->rec_truncated),
          (unsigned long)e->cum_dropped,
          (unsigned long)ops_unexported_total,
          (unsigned long)(s->seq_total > s_exp_boot_events + e->rec_exported
                              ? s->seq_total - s_exp_boot_events - e->rec_exported : 0),
          (unsigned long)((ops_unexported_total != s_ops_reported) + ops_changed));
    e->ops_unexported_next = ops_unexported_total;
}

/* Restore the reader state a call started from (failed or replayed build) */
static void obs_exp_restore_ranges(obs_exp_t *e)
{
    s_gap_n = e->gap_n_save;
    for (uint32_t k = 0; k < FINDER_OBS_GAP_MAX; k++) {
        s_gap_first[k] = e->gap_first_save[k];
        s_gap_last[k] = e->gap_last_save[k];
    }
    for (uint32_t k = 0; k < FINDER_OBS_HIST_MAX; k++) {
        e->snap->hist[k].last_unexported = e->hist_unexp_save[k];
    }
}

/* Apply the reader-state changes of a complete document.  Document field
 * consistency: every cumulative total written into the document (lost_total,
 * dropped_total, truncated_total, op counts) equals the value after this
 * function applied the same deltas. */
static void obs_exp_apply(obs_exp_t *e)
{
    obs_snap_t *s = e->snap;
    /* published gap ranges and the fence (ranges of this call) */
    obs_exp_fence_commit(e);
    obs_gap_push_commit(e);
    if (s_boot_session > 1 && s_change_prior_session) {
        /* the replaced boot's unreported overwrites were included in
         * s_change_dropped_total at publish; only boot_lost adds here */
        s_exp_lost_total += s_exp_lost_pending;
        s_exp_boot_events = 0;   /* the boot-event counter starts over */
    }
    s_exp_lost_total += e->pub_lost_delta;
    s_change_prior_session = false;
    s_exp_reset_flag = false;
    s_exp_lost_pending = 0;
    if (e->rec_truncated > 0) {
        s_trunc_marker_pending = true;
    }
    if (e->incremental) {
        s_exp_skipped_total += e->skip;
        for (uint32_t k = 0; k < e->rec_exported; k++) {
            const finder_obs_event_t *ev = &s->events[e->skip + k];
            if (ev->seq == 0 || ev->op_generation == 0) {
                continue;
            }
            exphist_add(ev->op_generation, ev->op_alias, ev->seq + e->off, true);
        }

        s_exp_boot_events += e->rec_exported;
        s_ops_reported = e->ops_unexported_next;
        for (uint32_t k = 0; k < FINDER_OBS_HIST_MAX; k++) {
            s->hist[k].last_unexported = e->hist_unexp_next[k];
        }
    }
    s_exp_trunc_total += e->rec_truncated;
    s_exp_exported_total += e->rec_exported;
}

/* Commit: the complete document is handed out and the reader state moves */
static void obs_exp_commit(obs_exp_t *e)
{
    finder_obs_export_buf_t *out = (finder_obs_export_buf_t *)e->out;
    finder_obs_export_t *info = &out->info;
    if (e->b.full || e->b.used >= e->b.cap) {
        /* An incomplete document is never handed out: nothing moves except
         * the truncation accounting.  Gaps and boot records are re-emitted
         * by the next call; the truncated events are counted here and
         * later calls report them with a fence / truncation marker. */
        out->text[0] = '\0';
        info->bytes = 0;
        info->ok = false;
        obs_exp_restore_ranges(e);
        /* only events accepted by the receiver before it ran full advance
         * the cursor; the rest are counted truncated.  A pending fence is
         * consumed here as well (nothing in this document was delivered):
         * the indexes it covers are never reported later as gaps; a boot
         * change in the same call delivers its boot records as events. */
        if (e->incremental) {
            if (e->fence_take && s_trunc_marker_pending &&
                (int64_t)e->fence_take_gb - (int64_t)e->fence_take_ga >= 0) {
                obs_gap_push(e->fence_take_ga, e->fence_take_gb);
            }
            s_trunc_marker_pending = false;
            if (e->pending > 0 && e->rec_exported < e->pending) {
                s_exp_trunc_total += e->pending - e->rec_exported;
                s_trunc_marker_pending = true;
            }
        }
        return;
    }
    obs_exp_apply(e);
    info->bytes = (uint32_t)e->b.used;
    info->events = e->rec_exported;
    info->ok = true;
}

void finder_obs_export_json(finder_obs_export_buf_t *out, size_t out_len,
                            bool incremental, int64_t now_ms)
{
    if (out == NULL) {
        return;
    }
    memset(&out->info, 0, sizeof(out->info));
    out->text[0] = '\0';
    bool reader_ok = OBS_READER_TAKE();
    /* reset_detected is a property of THIS document: the first document
     * after a boot, or the first after a published session was replaced */
    bool reset_before = s_exp_reset_flag ||
                        (s_change_pending != 0 && s_change_prior_session) ||
                        (s_boot_session == 0);
    obs_publish_change_locked();
    obs_snap_t *s = &s_snap;
    snap_take(s);
    finder_obs_export_t *info = &out->info;
    info->boot_alias = s->boot_alias;
    info->link_generation = s->link_gen;
    info->op_generation = s->op_gen;
    copy_text(info->op_alias, sizeof(info->op_alias), s->op_alias, true);
    if (!reader_ok) {
        info->lock_busy = 1u;
        info->ok = false;
        return;
    }
    static obs_exp_t e_static;     /* reader lock held: single instance */
    obs_exp_t *e = &e_static;
    s_exp_reset_flag = reset_before;      /* header is written by begin */
    obs_exp_begin(e, out, out_len, incremental, now_ms, s);
    info->reset_detected = reset_before;
    info->lost = s_exp_lost_total + s_exp_lost_pending;
    info->dropped = e->cum_dropped;
    info->truncated = s_exp_trunc_total;
    info->skipped = s_exp_skipped_total + (incremental ? e->skip : 0u);
    obs_exp_session_markers(e);
    obs_exp_gaps(e);
    obs_exp_events(e);
    obs_exp_fence(e);
    if (e->rec_exported < e->pending) {
        e->rec_truncated = e->pending - e->rec_exported;
        obs_truncated_marker(e);
    }
    obs_exp_trailer(e);
    obs_exp_commit(e);
    info->lost = s_exp_lost_total + s_exp_lost_pending;
    info->dropped = s_change_dropped_total;
    info->truncated = s_exp_trunc_total;
    info->reset_detected = reset_before;
    OBS_READER_GIVE();
}

/* Summary tail window: the last 16 events at most (n > 16 ? n - 16 : 0).
 * Out of line so the bound is one small function. */
static void tail_start_bound(uint32_t *out_start, uint32_t n)
{
    uint32_t tail_start = n > 16 ? n - 16 : 0;
    *out_start = tail_start;
}

size_t finder_obs_summary_json(char *out, size_t out_len, int64_t now_ms)
{
    if (out == NULL || out_len < 64) {
        return 0;
    }
    bool reader_ok = OBS_READER_TAKE();
    obs_snap_t *s = &s_snap;
    snap_take(s);
    const finder_obs_counters_t *c = &s->counters;
    char *p = out;
    size_t left = out_len;
    size_t used = 0;
    int n = snprintf(p, left,
                "{\"v\":2,\"build\":\"%s\",\"boot_reason\":%lu,"
                "\"boot_ms\":%lu,\"now_ms\":%lld,\"ring_cap\":%u,"
                "\"events\":%lu,\"dropped\":%lu,\"lost_samples\":%lu,"
                "\"boot_alias\":%lu,\"session\":%lu,"
                "\"counters\":{"
                "\"touch_samples\":%lu,\"touch_read_errors\":%lu,"
                "\"touch_press_edges\":%lu,\"touch_release_edges\":%lu,"
                "\"touch_max_points\":%lu,\"press_accepted\":%lu,"
                "\"press_merged\":%lu,\"press_rejected\":%lu,"
                "\"stop_sent\":%lu,\"stop_send_failed\":%lu,"
                "\"resp_matched\":%lu,\"resp_rejected\":%lu,"
                "\"timeout_commits\":%lu,\"ui_render\":%lu,"
                "\"ui_render_skipped\":%lu,\"ui_commits\":%lu,"
                "\"final\":[%lu,%lu,%lu,%lu,%lu,%lu]},"
                "\"events_tail\":[",
                c->build_id, (unsigned long)c->boot_reason,
                (unsigned long)c->boot_ms_override, (long long)now_ms,
                (unsigned)FINDER_OBS_RING_CAPACITY,
                (unsigned long)s->event_count,
                (unsigned long)c->dropped_events,
                (unsigned long)c->lost_samples,
                (unsigned long)s->boot_alias,
                (unsigned long)(s_boot_session ? s_boot_session : 1),
                (unsigned long)c->touch_samples,
                (unsigned long)c->touch_read_errors,
                (unsigned long)c->touch_press_edges,
                (unsigned long)c->touch_release_edges,
                (unsigned long)c->touch_max_points,
                (unsigned long)c->stop_press_accepted,
                (unsigned long)c->stop_press_merged,
                (unsigned long)c->stop_press_rejected,
                (unsigned long)c->stop_sent,
                (unsigned long)c->stop_send_failed,
                (unsigned long)c->stop_resp_matched,
                (unsigned long)c->stop_resp_rejected,
                (unsigned long)c->stop_timeout_commits,
                (unsigned long)c->render_calls,
                (unsigned long)c->render_skipped,
                (unsigned long)c->ui_commits,
                (unsigned long)c->stop_final_states[1],
                (unsigned long)c->stop_final_states[2],
                (unsigned long)c->stop_final_states[3],
                (unsigned long)c->stop_final_states[4],
                (unsigned long)c->stop_final_states[5],
                (unsigned long)c->stop_final_states[0]);
    if (n < 0 || (size_t)n >= left) {
        if (reader_ok) {
            OBS_READER_GIVE();
        }
        return 0;
    }
    used = (size_t)n;
    p = out + used;
    left = out_len - used;
    uint32_t count = s->event_count;
    uint32_t tail_start;
    tail_start_bound(&tail_start, count);
    for (uint32_t i = tail_start; i < count; i++) {
        const finder_obs_event_t *ev = &s->events[i];
        n = snprintf(p, left,
                     "%s{\"seq\":%lu,\"ms\":%lld,\"src\":\"%s\","
                     "\"alias\":\"%s\",\"event\":\"%s\",\"result\":\"%s\","
                     "\"reason\":\"%s\",\"boot_alias\":%lu,"
                     "\"link_generation\":%lu,\"op_generation\":%lu}",
                     (i == tail_start) ? "" : ",", (unsigned long)ev->seq,
                     (long long)ev->monotonic_ms, source_name(ev->source),
                     ev->op_alias, ev->event, ev->result, ev->reason,
                     (unsigned long)ev->boot_alias,
                     (unsigned long)ev->link_generation,
                     (unsigned long)ev->op_generation);
        if (n < 0 || (size_t)n >= left) {
            if (reader_ok) {
                OBS_READER_GIVE();
            }
            return 0;
        }
        used += (size_t)n;
        p = out + used;
        left = out_len - used;
    }
    n = snprintf(p, left, "]}");
    if (n < 0 || (size_t)n >= left) {
        if (reader_ok) {
            OBS_READER_GIVE();
        }
        return 0;
    }
    used += (size_t)n;
    if (reader_ok) {
        OBS_READER_GIVE();
    }
    return used;
}

#else /* !FINDER_SIM_STOP_ENABLED */

/* Default (non-SIM) build: the STOP observability ring, counters and the
 * controlled export do not exist.  Only no-op stubs remain so the shared
 * callers in main.c / usb_link.c link unchanged: no event is recorded, the
 * summary is empty, and finder_obs_export_json produces no document. */
void finder_obs_copy_alias(char out[FINDER_OBS_ALIAS_MAX], const char *in)
{
    if (out != NULL) {
        out[0] = '\0';
    }
    (void)in;
}
void finder_obs_init(const char *build_id, uint32_t boot_reason, int64_t now_ms)
{
    (void)build_id; (void)boot_reason; (void)now_ms;
}
void finder_obs_set_boot(uint32_t boot_reason, int64_t now_ms)
{
    (void)boot_reason; (void)now_ms;
}
uint32_t finder_obs_boot_reason(void) { return 0u; }
uint32_t finder_obs_boot_alias(void) { return 0u; }
void finder_obs_set_link_generation(uint32_t generation) { (void)generation; }
bool finder_obs_event(finder_obs_source_t source, const char *op_alias,
                      const char *event, int64_t monotonic_ms,
                      const char *result, const char *reason)
{
    (void)source; (void)op_alias; (void)event; (void)monotonic_ms;
    (void)result; (void)reason;
    return false;
}
void finder_obs_op_begin(const char *op_alias, uint32_t generation)
{
    (void)op_alias; (void)generation;
}
const char *finder_obs_op_alias(void) { return ""; }
void finder_obs_op_alias_snapshot(char out[FINDER_OBS_ALIAS_MAX], uint32_t *generation)
{
    if (out != NULL) {
        out[0] = '\0';
    }
    if (generation != NULL) {
        *generation = 0u;
    }
}
uint32_t finder_obs_count(void) { return 0u; }
bool finder_obs_get(uint32_t index, finder_obs_event_t *out)
{
    (void)index; (void)out;
    return false;
}
const finder_obs_counters_t *finder_obs_counters(void)
{
    static const finder_obs_counters_t s_empty;   /* no ring in the default build */
    return &s_empty;
}
void finder_obs_reset(void) {}
void finder_obs_note_touch_sample(uint8_t points, bool read_error, bool press,
                                  bool release)
{
    (void)points; (void)read_error; (void)press; (void)release;
}
void finder_obs_note_touch_lost(void) {}
void finder_obs_note_ui_render(bool visible, bool hit, bool suppressed,
                               finder_obs_source_t source, const char *reason,
                               int64_t monotonic_ms)
{
    (void)visible; (void)hit; (void)suppressed; (void)source; (void)reason;
    (void)monotonic_ms;
}
void finder_obs_note_stop_press(int press_result, uint32_t generation,
                                int64_t monotonic_ms)
{
    (void)press_result; (void)generation; (void)monotonic_ms;
}
void finder_obs_note_stop_sent(int64_t monotonic_ms) { (void)monotonic_ms; }
void finder_obs_note_stop_send_failed(const char *reason, int64_t monotonic_ms)
{
    (void)reason; (void)monotonic_ms;
}
void finder_obs_note_stop_resp(bool matched, const char *reason,
                               int64_t monotonic_ms)
{
    (void)matched; (void)reason; (void)monotonic_ms;
}
void finder_obs_note_stop_final(int state, const char *reason,
                                int64_t monotonic_ms)
{
    (void)state; (void)reason; (void)monotonic_ms;
}
void finder_obs_note_ui_commit(int state, uint32_t generation,
                               int64_t monotonic_ms)
{
    (void)state; (void)generation; (void)monotonic_ms;
}
size_t finder_obs_summary_json(char *out, size_t out_len, int64_t now_ms)
{
    (void)now_ms;
    if (out != NULL && out_len > 0u) {
        out[0] = '\0';
    }
    return 0u;
}
void finder_obs_export_json(finder_obs_export_buf_t *out, size_t out_len,
                            bool incremental, int64_t now_ms)
{
    (void)out_len; (void)incremental; (void)now_ms;
    if (out != NULL) {
        memset(&out->info, 0, sizeof(out->info));
        out->text[0] = '\0';
    }
}

#endif
