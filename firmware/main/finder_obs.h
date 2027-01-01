/* Phase 15R4 SIM-only observability: fixed-capacity counters, a bounded
 * in-memory event ring and an on-demand redacted summary.  Pure C (no
 * ESP-IDF calls) so host tests compile the same code.  The default build
 * (FINDER_SIM_STOP_ENABLED == 0) compiles none of this file.
 *
 * Privacy rules: events never carry device ids, secrets, session ids, HMAC
 * tags, pairing codes, request keys or raw wire frames.  Only short test
 * aliases (op_alias), enum names, counters and monotonic milliseconds are
 * recorded.  Nothing is stored in NVS and nothing is sent automatically.
 *
 * Phase 15R4A-5 (SIM-only): each event names the boot alias, the link
 * generation (usb_link.c), a per-round operation alias (op_alias) and the
 * operation generation (op_generation); every event has a strictly
 * increasing event_index (== seq).  Repeated identical UI render states only
 * update counters.  One in-RAM export receiver (a bounded text buffer) can
 * receive an incremental export: only events not exported yet, with explicit
 * loss/overwrite/truncation counters.  No new external command is added. */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define FINDER_OBS_RING_CAPACITY 64u
#define FINDER_OBS_SOURCE_MAX     8
#define FINDER_OBS_ALIAS_MAX      16
#define FINDER_OBS_EVENT_MAX      24
#define FINDER_OBS_RESULT_MAX     16
#define FINDER_OBS_REASON_MAX     24

/* Phase 15R4A-5 history beyond the ring: counters of events that left the
 * ring unexported (per operation); a synthetic loss marker carries the last
 * one.  Export receiver buffer: static, no allocation. */
#define FINDER_OBS_HIST_MAX       16u
#define FINDER_OBS_EXPORT_CAP     16384u
#define FINDER_OBS_MODE_REALTIME  0u
#define FINDER_OBS_MODE_SNAPSHOT  1u

typedef struct {
    uint32_t seq;              /* event_index: strictly increasing, never reused */
    int64_t monotonic_ms;
    uint8_t source;
    uint8_t side;
    uint32_t boot_alias;       /* random per-boot alias (never the build id) */
    uint32_t link_generation;  /* usb_link.c link generation at record time */
    uint32_t op_generation;    /* usb_link.c STOP/Sync generation at record time */
    uint8_t mode;              /* FINDER_OBS_MODE_REALTIME / _SNAPSHOT (marker) */
    char op_alias[FINDER_OBS_ALIAS_MAX];
    char event[FINDER_OBS_EVENT_MAX];
    char result[FINDER_OBS_RESULT_MAX];
    char reason[FINDER_OBS_REASON_MAX];
} finder_obs_event_t;

typedef struct {
    uint32_t ring_count;       /* events currently stored (bounded) */
    uint32_t ring_next;
    uint32_t dropped_events;   /* ring overflow: oldest overwritten */
    uint32_t local_events;     /* accepted by local API */
    uint32_t render_calls;
    uint32_t ui_commits;
    uint32_t touch_samples;
    uint32_t touch_press_edges;
    uint32_t touch_release_edges;
    uint32_t touch_max_points;
    uint32_t touch_read_errors;
    uint32_t stop_press_accepted;
    uint32_t stop_press_merged;
    uint32_t stop_press_rejected;
    uint32_t stop_registered;
    uint32_t stop_sent;
    uint32_t stop_send_failed;
    uint32_t stop_resp_matched;
    uint32_t stop_resp_rejected;
    uint32_t stop_timeout_commits;
    uint32_t stop_final_states[8];  /* indexed by finder_stop_state_t */
    uint32_t lost_samples;     /* diagnostic capture gaps reported by callers */
    uint32_t boot_ms_override;
    uint32_t boot_reason;
    char build_id[24];
    /* Phase 15R4A-5 additions (appended; existing fields keep their order). */
    uint32_t boot_alias;
    uint32_t render_skipped;   /* identical UI render states: counters only */
    uint32_t render_state_changes;
    uint32_t lock_busy;        /* internal lock not taken: event recorded unlocked */
    uint32_t exported_events;  /* events written to the export receiver */
    uint32_t exp_skipped;      /* ring entries skipped as already exported */
    uint32_t export_truncations; /* events lost from the export receiver (too small) */
    uint32_t exported_dropped; /* ring overwrites covered by an unexported marker */
    uint32_t events_lost;      /* events never exported before leaving the ring */
    uint32_t export_calls;
    uint32_t last_op_generation; /* most recently recorded operation generation */
    char last_op_alias[FINDER_OBS_ALIAS_MAX];
} finder_obs_counters_t;

typedef enum {
    FINDER_OBS_SRC_BSP = 0,
    FINDER_OBS_SRC_TOUCH_SM,
    FINDER_OBS_SRC_STOP_TRIGGER,
    FINDER_OBS_SRC_STOP_TASK,
    FINDER_OBS_SRC_LINK_RX,
    FINDER_OBS_SRC_UI,
    FINDER_OBS_SRC_HEARTBEAT,
    FINDER_OBS_SRC_SYSTEM,
    /* Phase 15R4A-5 stage sources (appended; wire name in source_name()). */
    FINDER_OBS_SRC_CAPTURE,    /* BSP touch count read by the touch loop */
    FINDER_OBS_SRC_GATEWAY,    /* relay verified + forwarded finder.stop */
    FINDER_OBS_SRC_DISPATCH,   /* L1 host dispatcher accepted the STOP */
    FINDER_OBS_SRC_MOUNT,      /* FakeMount native Stop enter / return */
    FINDER_OBS_SRC_CAP,        /* bound capability / operator config */
    FINDER_OBS_SRC_CONFIG,     /* configuration / admission refusal */
} finder_obs_source_t;

/* Per-entry result returned by the snapshot/export helpers. */
typedef struct {
    uint32_t events;          /* events exported in this call (markers excluded) */
    uint32_t bytes;           /* bytes written (excluding the final NUL) */
    uint32_t dropped;         /* ring overwrites newly covered (cumulative) */
    uint32_t lost;            /* events never exported before leaving the ring (cumulative) */
    uint32_t truncated;       /* events that did not fit the receiver (cumulative) */
    uint32_t skipped;         /* ring entries already exported earlier (skipped this call) */
    uint32_t lock_busy;       /* internal lock was not free: snapshot taken unlocked */
    bool reset_detected;      /* device restarted since the previous export */
    uint32_t boot_alias;
    uint32_t link_generation;
    uint32_t op_generation;
    char op_alias[FINDER_OBS_ALIAS_MAX];
    bool ok;                  /* out was large enough for the receiver and the document */
} finder_obs_export_t;

typedef struct {
    finder_obs_export_t info;
    char text[FINDER_OBS_EXPORT_CAP];  /* NUL-terminated JSON document */
} finder_obs_export_buf_t;

void finder_obs_init(const char *build_id, uint32_t boot_reason, int64_t now_ms);
void finder_obs_set_boot(uint32_t boot_reason, int64_t now_ms);
uint32_t finder_obs_boot_reason(void);
uint32_t finder_obs_boot_alias(void);

/* usb_link.c publishes its SIM link generation (called from sim_cap_clear /
 * hello session change, outside the STOP lock); events carry it. */
void finder_obs_set_link_generation(uint32_t generation);

/* Record one event into the bounded ring; returns false if dropped. */
bool finder_obs_event(finder_obs_source_t source, const char *op_alias,
                      const char *event, int64_t monotonic_ms,
                      const char *result, const char *reason);
/* Phase 15R4A-5: start a new operation round.  op_alias is the short
 * operation alias ("stop1", "stop2", ...); generation is the operation
 * generation the following notes belong to. */
void finder_obs_op_begin(const char *op_alias, uint32_t generation);
/* Current operation alias (callers read it to pass to finder_obs_event). */
const char *finder_obs_op_alias(void);
/* Consistent copy of the current operation alias/generation (short spin
 * critical section) for readers on other tasks. */
void finder_obs_op_alias_snapshot(char out[FINDER_OBS_ALIAS_MAX], uint32_t *generation);
uint32_t finder_obs_count(void);
bool finder_obs_get(uint32_t index, finder_obs_event_t *out);
const finder_obs_counters_t *finder_obs_counters(void);
void finder_obs_reset(void);

/* Counter helpers (callers keep them tiny and allocation-free). */
void finder_obs_note_touch_sample(uint8_t points, bool read_error, bool press,
                                  bool release);
void finder_obs_note_touch_lost(void);
void finder_obs_note_ui_render(bool visible, bool hit, bool suppressed,
                               finder_obs_source_t source, const char *reason,
                               int64_t monotonic_ms);
void finder_obs_note_stop_press(int press_result, uint32_t generation,
                                int64_t monotonic_ms);
void finder_obs_note_stop_sent(int64_t monotonic_ms);
void finder_obs_note_stop_send_failed(const char *reason, int64_t monotonic_ms);
void finder_obs_note_stop_resp(bool matched, const char *reason,
                               int64_t monotonic_ms);
void finder_obs_note_stop_final(int state, const char *reason,
                                int64_t monotonic_ms);
void finder_obs_note_ui_commit(int state, uint32_t generation,
                               int64_t monotonic_ms);

/* On-demand redacted summary (JSON text into out; returns bytes written,
 * 0 on error or when out is too small).  Contains build id, boot reason,
 * counters and the last bounded events with short aliases only. */
size_t finder_obs_summary_json(char *out, size_t out_len, int64_t now_ms);

/* Phase 15R4A-5 incremental export into an in-memory receiver (the JSON
 * text buffer).  Each call writes only the events recorded since the last
 * call (bounded snapshot); a ring overwrite or loss before export is
 * reported through marker events and the cumulative loss counters.  A reset
 * (new boot) is reported with reset_detected and the new boot_alias. */
void finder_obs_export_json(finder_obs_export_buf_t *out, size_t out_len,
                            bool incremental, int64_t now_ms);

/* Short, printable alias sanitiser shared with callers: copies at most
 * FINDER_OBS_ALIAS_MAX-1 chars of [A-Za-z0-9_.-]; anything else becomes '_'. */
void finder_obs_copy_alias(char out[FINDER_OBS_ALIAS_MAX], const char *in);
