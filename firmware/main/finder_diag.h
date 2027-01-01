/* V0.4 Phase 11 — host diagnostics, layered device health and preview health
 * (pure C, no ESP-IDF dependencies so it can be host-tested).
 *
 * The device only reports what it can prove from local evidence:
 *   - USB transport: CRC-valid frames received recently (USB power alone is
 *     not proof that a host is running).
 *   - Relay/Gateway/SharpCap/Adapter: the relay's local host.diagnostics reply
 *     (answered even when the Gateway is down) for the current transport epoch.
 *   - Camera: the device's own camera.get poll.
 *   - Preview: last USB response / JPEG / new source frame identity / exposure
 *     / decode+transport errors over a sliding window.
 *
 * Upstream failures never assert downstream components are stopped: layers
 * without current evidence are UNKNOWN (confirmed=false).  A newer diagnostics
 * reply with a different transport epoch replaces — never merges with — older
 * host state.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define FINDER_DIAG_PROTOCOL_VERSION   1u
#define FINDER_DIAG_USB_SILENCE_MS     12000
#define FINDER_DIAG_HOST_STALE_MS      20000
#define FINDER_DIAG_CAMERA_STALE_MS    12000
#define FINDER_DIAG_AUTH_ERROR_HOLD_MS 15000
#define FINDER_DIAG_PV_WINDOW_MS       5000
#define FINDER_DIAG_PV_HISTORY         32
#define FINDER_DIAG_PV_DELAYED_HOLD_MS 1500
#define FINDER_DIAG_TEXT_MAX           64

/* Layer indices (order used by the System Status CONNECTION rows). */
typedef enum {
    FINDER_DIAG_LAYER_FIRMWARE = 0,
    FINDER_DIAG_LAYER_USB,
    FINDER_DIAG_LAYER_RELAY,
    FINDER_DIAG_LAYER_AUTH,
    FINDER_DIAG_LAYER_GATEWAY,
    FINDER_DIAG_LAYER_SHARPCAP,
    FINDER_DIAG_LAYER_ADAPTER,
    FINDER_DIAG_LAYER_CAMERA,
    FINDER_DIAG_LAYER_PREVIEW,
    FINDER_DIAG_LAYER_COUNT
} finder_diag_layer_t;

typedef enum {
    FINDER_DIAG_ST_UNKNOWN = 0,
    FINDER_DIAG_ST_STARTING,
    FINDER_DIAG_ST_READY,
    FINDER_DIAG_ST_UNAVAILABLE,
    FINDER_DIAG_ST_ERROR,
    FINDER_DIAG_ST_RECOVERING,
} finder_diag_state_t;

/* Roles match the firmware label roles (LBL_TEXT..LBL_BAD). */
enum {
    FINDER_DIAG_ROLE_TEXT = 0,
    FINDER_DIAG_ROLE_DIM = 1,
    FINDER_DIAG_ROLE_ACCENT = 2,
    FINDER_DIAG_ROLE_INFO = 3,
    FINDER_DIAG_ROLE_OK = 4,
    FINDER_DIAG_ROLE_BAD = 5,
};

typedef enum {
    FINDER_DIAG_LINK_STARTING = 0,
    FINDER_DIAG_LINK_UNPAIRED,
    FINDER_DIAG_LINK_PAIRED,
    FINDER_DIAG_LINK_REVOKED,
} finder_diag_link_t;

typedef enum {
    FINDER_DIAG_CAM_STATE_NONE = 0,
    FINDER_DIAG_CAM_STATE_MISSING,
    FINDER_DIAG_CAM_STATE_NOT_OPEN,
    FINDER_DIAG_CAM_STATE_OPEN,
} finder_diag_camera_dev_t;

/* Message priority: larger value = higher priority (solve assist restore
 * unconfirmed at 9 is highest; 1 is the lowest non-critical notice).  High
 * priority is never overwritten. */
typedef enum {
    FINDER_MSG_PRIO_NONE = 0,
    FINDER_MSG_PRIO_INFO = 1,
    FINDER_MSG_PRIO_OPERATION = 2,
    FINDER_MSG_PRIO_PREVIEW = 3,
    FINDER_MSG_PRIO_CAMERA = 4,
    FINDER_MSG_PRIO_HOST = 5,
    FINDER_MSG_PRIO_USB = 6,
    FINDER_MSG_PRIO_RESOURCE = 7,
    FINDER_MSG_PRIO_AUTH = 8,
    FINDER_MSG_PRIO_ASSIST = 9,
} finder_msg_priority_t;

bool finder_msg_should_replace(uint8_t current_prio, uint8_t new_prio);
bool finder_msg_should_clear(uint8_t current_prio, uint8_t max_prio);

/* ---- host diagnostics snapshot (one relay reply) ------------------------ */

typedef struct {
    bool valid;
    uint16_t protocol_version;
    uint32_t transport_epoch;
    int64_t received_ms;
    char relay_status[24];
    char gateway_status[24];
    char gateway_build[48];
    char sharpcap_status[24];
    char adapter_status[24];
    char adapter_build[48];
    char camera_status[24];
    char camera_name[64];
    char preview_status[24];
    bool has_last_frame_age;
    int64_t last_frame_age_ms;
    char last_error_category[32];
} finder_diag_host_t;

void finder_diag_host_clear(finder_diag_host_t *host);
/* Merge one fresh reply.  Returns true when the reply belongs to a new
 * transport epoch (or is the first reply): all older host state is discarded
 * before the new fields are stored.  A reply with a protocol_version newer
 * than this firmware understands is ignored (unknown fields stay unknown). */
bool finder_diag_host_apply(finder_diag_host_t *host,
                            const finder_diag_host_t *incoming);
bool finder_diag_host_fresh(const finder_diag_host_t *host, int64_t now_ms);

/* ---- preview health (sliding window + exposure-aware classification) ---- */

typedef enum {
    FINDER_PVSTATE_UNKNOWN = 0,
    FINDER_PVSTATE_STARTING,
    FINDER_PVSTATE_RESTORING,
    FINDER_PVSTATE_LIVE,
    FINDER_PVSTATE_WAITING,
    FINDER_PVSTATE_DELAYED,
    FINDER_PVSTATE_FROZEN,
} finder_preview_health_state_t;

typedef struct {
    int64_t last_update_ms;      /* last delivered update (JPEG or repeat meta) */
    int64_t last_jpeg_ms;        /* last JPEG payload received */
    int64_t last_new_source_ms;  /* last changed source frame identity */
    bool have_update;
    bool have_jpeg;
    bool have_source_identity;
    char source_id[64];
    uint32_t jpeg_frames;        /* full JPEG payloads received */
    uint32_t rendered_frames;    /* frames decoded and submitted to LVGL */
    uint32_t meta_only_frames;   /* repeat metadata without JPEG payload */
    uint32_t source_changes;     /* advancing source frame identities */
    int64_t last_render_ms;      /* last decoded/submitted frame */
    bool exposure_known;
    float exposure_ms;
    bool host_state_known;
    char host_state[12];         /* live / waiting / stalled / unknown */
    bool session_active;
    bool restoring;
    bool have_session_frame;
    int64_t session_start_ms;
    int64_t first_sample_ms;
    int64_t update_stamps[FINDER_DIAG_PV_HISTORY];
    int update_head;
    int update_count;
    int64_t source_stamps[FINDER_DIAG_PV_HISTORY];
    int source_head;
    int source_count;
    uint32_t decode_errors;
    uint32_t transport_errors;
    uint8_t published_state;     /* hysteresis (UI thread only) */
    int64_t published_since_ms;
    uint8_t candidate_state;
    int64_t candidate_since_ms;
} finder_preview_health_t;

typedef struct {
    uint8_t state;               /* finder_preview_health_state_t */
    bool confirmed;              /* based on current evidence */
    bool session_active;
    bool have_update;
    int64_t update_age_ms;       /* -1 unknown */
    bool have_jpeg;
    bool have_new_source;
    int64_t last_update_ms;
    int64_t last_jpeg_ms;
    int64_t new_frame_age_ms;    /* -1 unknown (no reliable frame identity) */
    bool exposure_known;
    float exposure_ms;
    bool have_host_state;
    char host_state[12];
    uint32_t jpeg_frames;
    uint32_t rendered_frames;
    uint32_t meta_only_frames;
    uint32_t source_changes;
    int64_t last_render_ms;
    float update_fps;            /* -1 when no window data */
    bool source_fps_known;
    float source_fps;            /* -1 when identity unavailable */
    uint32_t decode_errors;
    uint32_t transport_errors;
} finder_preview_metrics_t;

void finder_pv_init(finder_preview_health_t *p);
/* Clear per-link session/freshness state but keep cumulative error counters. */
void finder_pv_reset(finder_preview_health_t *p);
void finder_pv_note_session_start(finder_preview_health_t *p, int64_t now_ms,
                                  bool restoring);
void finder_pv_note_session_end(finder_preview_health_t *p, int64_t now_ms);
/* Record an update (full JPEG or meta-only repeat) with explicit flags so a
 * repeat reply can advance source identity without claiming a JPEG arrived or
 * a frame was re-rendered. */
void finder_pv_note_update(finder_preview_health_t *p, int64_t now_ms,
                           const char *source_id, float exposure_ms,
                           const char *host_state, bool jpeg_present,
                           bool rendered);
/* Backwards-compatible wrapper for a full rendered frame. */
void finder_pv_note_frame(finder_preview_health_t *p, int64_t now_ms,
                          const char *source_id, float exposure_ms,
                          const char *host_state);
void finder_pv_note_decode_error(finder_preview_health_t *p, int64_t now_ms);
void finder_pv_note_transport_error(finder_preview_health_t *p, int64_t now_ms);
/* Explicit Retry preview / resume after pause: the same preview session is
 * re-established; no other client's session is touched. */
void finder_pv_note_resume(finder_preview_health_t *p, int64_t now_ms,
                           bool restoring);

/* Classify and update hysteresis state (mutates only published_* fields). */
void finder_pv_compute(finder_preview_health_t *p, int64_t now_ms,
                       bool link_paired, bool paused,
                       finder_preview_metrics_t *out);

/* ---- layered report ------------------------------------------------------ */

typedef struct {
    int64_t now_ms;
    uint8_t link_state;             /* finder_diag_link_t */
    bool link_code_present;
    int64_t last_usb_rx_ms;         /* monotonic ms, 0 = never */
    int64_t last_auth_error_ms;     /* RESP 401 observed, 0 = never */
    int64_t last_auth_ok_ms;        /* authenticated reply observed, 0 = never */
    bool camera_poll_ok;
    int64_t camera_updated_ms;
    bool camera_connected;
    uint8_t camera_device_state;    /* finder_diag_camera_dev_t */
    char camera_name[64];
} finder_diag_facts_t;

typedef struct {
    uint8_t state;                  /* finder_diag_state_t */
    int64_t updated_ms;
    bool confirmed;
    bool recovering;
    char reason[40];
    char detail[64];
} finder_diag_layer_status_t;

typedef enum {
    FINDER_PRIMARY_WAITING_FOR_HOST = 0,
    FINDER_PRIMARY_USB_CONNECTED,
    FINDER_PRIMARY_PAIRING_REQUIRED,
    FINDER_PRIMARY_AUTHENTICATING,
    FINDER_PRIMARY_AUTH_FAILED,
    FINDER_PRIMARY_HOST_CONNECTED,
    FINDER_PRIMARY_GATEWAY_STARTING,
    FINDER_PRIMARY_GATEWAY_OFFLINE,
    FINDER_PRIMARY_SHARPCAP_OFFLINE,
    FINDER_PRIMARY_SHARPCAP_UNAVAILABLE,
    FINDER_PRIMARY_ADAPTER_UNAVAILABLE,
    FINDER_PRIMARY_NO_CAMERA,
    FINDER_PRIMARY_WAITING_CAMERA,
    FINDER_PRIMARY_CAMERA_READY,
    FINDER_PRIMARY_STARTING_PREVIEW,
    FINDER_PRIMARY_RESTORING_PREVIEW,
    FINDER_PRIMARY_PREVIEW_DELAYED,
    FINDER_PRIMARY_PREVIEW_FROZEN,
    FINDER_PRIMARY_READY,
    FINDER_PRIMARY_RECONNECTING,
} finder_primary_t;

typedef struct {
    finder_diag_layer_status_t layers[FINDER_DIAG_LAYER_COUNT];
    uint8_t primary;                /* finder_primary_t */
    bool primary_recovering;
    bool host_fresh;
    int64_t host_age_ms;            /* -1 when no host snapshot */
    char last_error_category[32];   /* empty when none; only meaningful if host_fresh */
    finder_preview_metrics_t preview;
} finder_diag_report_t;

void finder_diag_compute(const finder_diag_facts_t *facts,
                         const finder_diag_host_t *host,
                         finder_preview_health_t *pv,
                         bool preview_paused,
                         finder_diag_report_t *out);

const char *finder_diag_primary_text(uint8_t primary);
uint8_t finder_diag_primary_role(uint8_t primary);
const char *finder_diag_preview_state_text(uint8_t pv_state);
const char *finder_diag_layer_value(const finder_diag_report_t *report,
                                    uint8_t layer);
const char *finder_diag_state_text(uint8_t state);
