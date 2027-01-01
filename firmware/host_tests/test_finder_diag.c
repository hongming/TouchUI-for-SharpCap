/* Host test for firmware/main/finder_diag.c (Phase 11 diagnostics model).
 *
 * Pure C; no ESP-IDF required.  Covers evidence-based layered status,
 * upstream-failure isolation, preview health with exposure-aware thresholds
 * and duplicate-frame handling, stale/epoch clearing, and message priority.
 */
#include <stdio.h>
#include <string.h>

#include "finder_diag.h"

static int g_failures = 0;

#define CHECK(cond) do { \
    if (!(cond)) { \
        printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
        g_failures++; \
    } \
} while (0)

#define CHECK_STR(actual, expected) do { \
    const char *_a = (actual); \
    const char *_e = (expected); \
    if (_a == NULL || strcmp(_a, _e) != 0) { \
        printf("FAIL %s:%d: got '%s' want '%s'\n", __FILE__, __LINE__, \
               _a ? _a : "(null)", _e); \
        g_failures++; \
    } \
} while (0)

static finder_diag_facts_t base_facts(void)
{
    finder_diag_facts_t f;
    memset(&f, 0, sizeof(f));
    f.now_ms = 100000;
    f.link_state = FINDER_DIAG_LINK_PAIRED;
    f.last_usb_rx_ms = 99000;
    f.last_auth_ok_ms = 99000;
    f.camera_poll_ok = true;
    f.camera_updated_ms = 99000;
    f.camera_connected = true;
    f.camera_device_state = FINDER_DIAG_CAM_STATE_OPEN;
    strcpy(f.camera_name, "ZWO ASI585MC");
    return f;
}

static finder_diag_host_t base_host(int64_t now_ms)
{
    finder_diag_host_t h;
    memset(&h, 0, sizeof(h));
    h.valid = true;
    h.protocol_version = FINDER_DIAG_PROTOCOL_VERSION;
    h.transport_epoch = 7;
    h.received_ms = now_ms - 1000;
    strcpy(h.relay_status, "ready");
    strcpy(h.gateway_status, "ready");
    strcpy(h.gateway_build, "touchui-control-20261220g");
    strcpy(h.sharpcap_status, "running");
    strcpy(h.adapter_status, "ready");
    strcpy(h.adapter_build, "touchui-adapter-20261225d");
    strcpy(h.camera_status, "ready");
    strcpy(h.camera_name, "ZWO ASI585MC");
    strcpy(h.preview_status, "active");
    h.has_last_frame_age = true;
    h.last_frame_age_ms = 800;
    return h;
}

static void set_now(finder_diag_facts_t *f, finder_diag_host_t *h, int64_t now_ms)
{
    f->now_ms = now_ms;
    f->last_usb_rx_ms = now_ms - 500;
    f->last_auth_ok_ms = now_ms - 500;
    if (f->camera_poll_ok) {
        f->camera_updated_ms = now_ms - 500;
    }
    h->received_ms = now_ms - 1000;
}

static void note_live_frame(finder_preview_health_t *pv, int64_t t,
                            const char *id, float exposure, const char *host_state)
{
    finder_pv_note_frame(pv, t, id, exposure, host_state);
}

static void test_power_only_and_usb_connected(void)
{
    finder_diag_facts_t f = base_facts();
    f.link_state = FINDER_DIAG_LINK_STARTING;
    f.last_usb_rx_ms = 0;
    f.last_auth_ok_ms = 0;
    f.camera_poll_ok = false;
    f.camera_updated_ms = 0;
    finder_diag_host_t h;
    finder_diag_host_clear(&h);
    finder_preview_health_t pv;
    finder_pv_init(&pv);
    finder_diag_report_t r;
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_WAITING_FOR_HOST);
    CHECK_STR(finder_diag_primary_text(r.primary), "Waiting for host");
    CHECK(r.layers[FINDER_DIAG_LAYER_USB].state == FINDER_DIAG_ST_STARTING);
    CHECK(!r.layers[FINDER_DIAG_LAYER_USB].confirmed);
    /* No host evidence yet: downstream layers must be Unknown, never down. */
    CHECK(r.layers[FINDER_DIAG_LAYER_GATEWAY].state == FINDER_DIAG_ST_UNKNOWN);
    CHECK(r.layers[FINDER_DIAG_LAYER_ADAPTER].state == FINDER_DIAG_ST_UNKNOWN);
    CHECK(r.layers[FINDER_DIAG_LAYER_CAMERA].state == FINDER_DIAG_ST_UNKNOWN);
    CHECK_STR(finder_diag_layer_value(&r, FINDER_DIAG_LAYER_CAMERA), "Unknown");

    /* USB CDC established, HELLO not answered yet -> USB connected. */
    f.last_usb_rx_ms = 99500;
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_USB_CONNECTED);
    CHECK_STR(finder_diag_primary_text(r.primary), "USB connected");
    CHECK_STR(finder_diag_layer_value(&r, FINDER_DIAG_LAYER_USB), "Connected");
}

static void test_pairing_auth_and_old_relay(void)
{
    finder_diag_facts_t f = base_facts();
    f.link_state = FINDER_DIAG_LINK_UNPAIRED;
    f.link_code_present = true;
    f.last_auth_ok_ms = 0;
    f.camera_poll_ok = false;
    finder_diag_host_t h;
    finder_diag_host_clear(&h);
    finder_preview_health_t pv;
    finder_pv_init(&pv);
    finder_diag_report_t r;
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_PAIRING_REQUIRED);
    CHECK_STR(finder_diag_layer_value(&r, FINDER_DIAG_LAYER_AUTH), "Pairing required");

    /* Freshly paired, no response yet -> Authenticating. */
    f.link_state = FINDER_DIAG_LINK_PAIRED;
    f.last_auth_ok_ms = 0;
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_AUTHENTICATING);
    CHECK(r.primary_recovering);
    CHECK(r.layers[FINDER_DIAG_LAYER_AUTH].state == FINDER_DIAG_ST_STARTING);

    /* Old relay without host.diagnostics: authenticated traffic proves the
     * link works, host layers remain Unknown (safe degradation). */
    f.last_auth_ok_ms = 99000;
    f.camera_poll_ok = true;
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_HOST_CONNECTED);
    CHECK(!r.host_fresh);
    CHECK(r.layers[FINDER_DIAG_LAYER_GATEWAY].state == FINDER_DIAG_ST_UNKNOWN);
    CHECK(r.layers[FINDER_DIAG_LAYER_GATEWAY].confirmed == false);
    CHECK(r.layers[FINDER_DIAG_LAYER_ADAPTER].state == FINDER_DIAG_ST_UNKNOWN);

    /* Device revoked by TouchUI. */
    f.link_state = FINDER_DIAG_LINK_REVOKED;
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_PAIRING_REQUIRED);
    CHECK_STR(finder_diag_layer_value(&r, FINDER_DIAG_LAYER_AUTH), "Revoked");

    /* Relay rejected the secret (401) while paired -> auth failure. */
    f.link_state = FINDER_DIAG_LINK_PAIRED;
    f.last_auth_error_ms = 99500;
    f.last_auth_ok_ms = 98000;
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_AUTH_FAILED);
    CHECK_STR(finder_diag_layer_value(&r, FINDER_DIAG_LAYER_AUTH), "Authentication failed");
    /* A newer authenticated reply clears the auth failure signal. */
    f.last_auth_ok_ms = 99900;
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_HOST_CONNECTED);
}

static void test_host_faults_do_not_assert_downstream(void)
{
    finder_diag_facts_t f = base_facts();
    f.camera_poll_ok = false;
    f.camera_updated_ms = 0;
    finder_diag_host_t h = base_host(f.now_ms);
    strcpy(h.gateway_status, "unavailable");
    strcpy(h.sharpcap_status, "unknown");
    strcpy(h.adapter_status, "unknown");
    strcpy(h.camera_status, "unknown");
    finder_preview_health_t pv;
    finder_pv_init(&pv);
    finder_diag_report_t r;
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_GATEWAY_OFFLINE);
    CHECK_STR(finder_diag_primary_text(r.primary), "Gateway offline");
    CHECK(r.layers[FINDER_DIAG_LAYER_GATEWAY].state == FINDER_DIAG_ST_UNAVAILABLE);
    CHECK(r.layers[FINDER_DIAG_LAYER_SHARPCAP].state == FINDER_DIAG_ST_UNKNOWN);
    CHECK(r.layers[FINDER_DIAG_LAYER_ADAPTER].state == FINDER_DIAG_ST_UNKNOWN);
    CHECK(r.layers[FINDER_DIAG_LAYER_CAMERA].state == FINDER_DIAG_ST_UNKNOWN);
    CHECK_STR(finder_diag_layer_value(&r, FINDER_DIAG_LAYER_GATEWAY), "Offline");
    CHECK_STR(finder_diag_layer_value(&r, FINDER_DIAG_LAYER_ADAPTER), "Unknown");

    /* Gateway starting (owned process alive, health not ready yet). */
    strcpy(h.gateway_status, "starting");
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_GATEWAY_STARTING);
    CHECK_STR(finder_diag_primary_text(r.primary), "Gateway starting");

    /* SharpCap process detected running but adapter bridge down. */
    strcpy(h.gateway_status, "ready");
    strcpy(h.sharpcap_status, "running");
    strcpy(h.adapter_status, "unavailable");
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_ADAPTER_UNAVAILABLE);
    CHECK_STR(finder_diag_layer_value(&r, FINDER_DIAG_LAYER_SHARPCAP), "Running");
    CHECK_STR(finder_diag_layer_value(&r, FINDER_DIAG_LAYER_ADAPTER), "Unavailable");

    /* SharpCap process state unknown (no reliable process probe) and the
     * adapter bridge is down: report the honest combined status. */
    strcpy(h.sharpcap_status, "unknown");
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_SHARPCAP_UNAVAILABLE);
    CHECK_STR(finder_diag_primary_text(r.primary), "SharpCap unavailable");

    /* SharpCap process confirmed offline. */
    strcpy(h.sharpcap_status, "offline");
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_SHARPCAP_OFFLINE);
    CHECK_STR(finder_diag_primary_text(r.primary), "SharpCap offline");
    CHECK_STR(finder_diag_layer_value(&r, FINDER_DIAG_LAYER_SHARPCAP), "Offline");
}

static void test_camera_states(void)
{
    finder_diag_facts_t f = base_facts();
    finder_diag_host_t h = base_host(f.now_ms);
    finder_preview_health_t pv;
    finder_pv_init(&pv);
    finder_diag_report_t r;
    f.camera_connected = false;
    f.camera_device_state = FINDER_DIAG_CAM_STATE_MISSING;
    strcpy(f.camera_name, "");
    strcpy(h.camera_status, "no_camera");
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_NO_CAMERA);
    CHECK_STR(finder_diag_primary_text(r.primary), "No camera");
    CHECK_STR(finder_diag_layer_value(&r, FINDER_DIAG_LAYER_CAMERA), "No camera");

    /* Camera disconnected (selected camera closed): same prompt, honest detail. */
    f.camera_device_state = FINDER_DIAG_CAM_STATE_NOT_OPEN;
    strcpy(h.camera_status, "disconnected");
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_NO_CAMERA);
    CHECK_STR(finder_diag_layer_value(&r, FINDER_DIAG_LAYER_CAMERA), "Disconnected");

    /* Stale camera poll while the host relay reports the camera: host value
     * is used; when everything is unknown, camera stays Unknown (not absent). */
    f.camera_poll_ok = false;
    strcpy(h.camera_status, "ready");
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.layers[FINDER_DIAG_LAYER_CAMERA].state == FINDER_DIAG_ST_READY);
    strcpy(h.camera_status, "unknown");
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_WAITING_CAMERA);
    CHECK(r.layers[FINDER_DIAG_LAYER_CAMERA].state == FINDER_DIAG_ST_UNKNOWN);
}

static void test_preview_health(void)
{
    finder_diag_facts_t f = base_facts();
    f.now_ms = 200000;
    finder_diag_host_t h = base_host(f.now_ms);
    finder_preview_health_t pv;
    finder_pv_init(&pv);
    finder_diag_report_t r;

    /* Session starting, no frame yet. */
    set_now(&f, &h, 200000);
    finder_pv_note_session_start(&pv, 199000, false);
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_STARTING_PREVIEW);
    CHECK_STR(finder_diag_preview_state_text(r.preview.state), "Starting");

    /* Normal live preview: frames with changing identity, 200 ms exposure. */
    int64_t t = 199200;
    for (int i = 0; i < 10; i++) {
        char id[32];
        snprintf(id, sizeof(id), "frame-%d", i);
        note_live_frame(&pv, t, id, 200.0f, "live");
        t += 200;
    }
    set_now(&f, &h, 201200); /* 200 ms after the last frame (frame-9 at 201000) */
    finder_pv_compute(&pv, f.now_ms, true, false, &r.preview);
    CHECK(r.preview.state == FINDER_PVSTATE_LIVE);
    CHECK(r.preview.confirmed);
    CHECK(r.preview.have_new_source);
    CHECK(r.preview.new_frame_age_ms == 200);
    CHECK(r.preview.source_fps_known);
    CHECK(r.preview.source_fps > 3.0f && r.preview.source_fps < 7.0f);
    CHECK(r.preview.update_fps > 3.0f && r.preview.update_fps < 7.0f);
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_READY);
    CHECK_STR(finder_diag_primary_text(r.primary), "Ready");

    /* Duplicate/identical JPEG refreshes are not new source frames: local
     * update age stays fresh while new-frame age grows. */
    for (int i = 0; i < 5; i++) {
        note_live_frame(&pv, 201200 + i * 200, "frame-9", 200.0f, "live");
    }
    set_now(&f, &h, 204000); /* 3.0 s since the last NEW source frame (201000) */
    finder_pv_compute(&pv, f.now_ms, true, false, &r.preview);
    CHECK(r.preview.update_age_ms == 2000);
    CHECK(r.preview.new_frame_age_ms == 3000);
    CHECK(r.preview.state == FINDER_PVSTATE_LIVE); /* held: delayed needs 1.5 s */
    set_now(&f, &h, 205600); /* still < 15 s wait limit; held > 1.5 s -> delayed */
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.preview.state == FINDER_PVSTATE_DELAYED);
    CHECK(r.primary == FINDER_PRIMARY_PREVIEW_DELAYED);
    CHECK_STR(finder_diag_primary_text(r.primary), "Preview delayed");
    set_now(&f, &h, 216500); /* > 15 s wait limit for 200 ms exposure */
    finder_pv_compute(&pv, f.now_ms, true, false, &r.preview);
    CHECK(r.preview.state == FINDER_PVSTATE_FROZEN);
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_PREVIEW_FROZEN);
    CHECK_STR(finder_diag_primary_text(r.primary), "Preview frozen");

    /* Recovery: a new source frame clears delayed/frozen immediately. */
    note_live_frame(&pv, 216200, "frame-10", 200.0f, "live");
    set_now(&f, &h, 216400);
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.preview.state == FINDER_PVSTATE_LIVE);
    CHECK(r.primary == FINDER_PRIMARY_READY);

    /* Long exposure (5 s): waiting 2 s and 4 s must not report frozen or
     * delayed; past ~1.5x exposure it becomes delayed, then frozen. */
    finder_pv_init(&pv);
    finder_pv_note_session_start(&pv, 300000, false);
    note_live_frame(&pv, 300100, "long-1", 5000.0f, "live");
    set_now(&f, &h, 302100);
    finder_pv_compute(&pv, f.now_ms, true, false, &r.preview);
    CHECK(r.preview.state == FINDER_PVSTATE_WAITING);
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_CAMERA_READY);
    CHECK_STR(finder_diag_layer_value(&r, FINDER_DIAG_LAYER_PREVIEW), "Waiting exposure");
    set_now(&f, &h, 304100);
    finder_pv_compute(&pv, f.now_ms, true, false, &r.preview);
    CHECK(r.preview.state == FINDER_PVSTATE_WAITING);
    finder_pv_compute(&pv, 308000, true, false, &r.preview); /* 7.9 s */
    CHECK(r.preview.state == FINDER_PVSTATE_WAITING);        /* held */
    finder_pv_compute(&pv, 310000, true, false, &r.preview);
    CHECK(r.preview.state == FINDER_PVSTATE_DELAYED);
    set_now(&f, &h, 320000); /* > 15 s wait limit */
    finder_pv_compute(&pv, f.now_ms, true, false, &r.preview);
    CHECK(r.preview.state == FINDER_PVSTATE_FROZEN);

    /* Without reliable source identity: only local update age is shown, no
     * invented source FPS and no frozen claim from repeated frames. */
    finder_pv_init(&pv);
    finder_pv_note_session_start(&pv, 400000, false);
    note_live_frame(&pv, 400200, NULL, -1.0f, NULL);
    note_live_frame(&pv, 400400, "", -1.0f, NULL);
    finder_pv_compute(&pv, 400600, true, false, &r.preview);
    CHECK(!r.preview.have_new_source);
    CHECK(!r.preview.source_fps_known);
    CHECK(r.preview.update_age_ms == 200);
    CHECK(r.preview.state == FINDER_PVSTATE_UNKNOWN);
    CHECK(!r.preview.confirmed);

    /* Decode / transport error counters. */
    finder_pv_note_decode_error(&pv, 401000);
    finder_pv_note_decode_error(&pv, 401100);
    finder_pv_note_transport_error(&pv, 401200);
    finder_pv_compute(&pv, 401300, true, false, &r.preview);
    CHECK(r.preview.decode_errors == 2);
    CHECK(r.preview.transport_errors == 1);

    /* Paused preview (settings page / screen off) is never frozen. */
    finder_pv_compute(&pv, 450000, true, true, &r.preview);
    CHECK(r.preview.state == FINDER_PVSTATE_UNKNOWN);
    CHECK(!r.preview.confirmed);

    /* Explicit Retry preview -> Restoring preview until a new frame arrives. */
    finder_pv_note_session_end(&pv, 460000);
    set_now(&f, &h, 460100);
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_RESTORING_PREVIEW);
    CHECK_STR(finder_diag_primary_text(r.primary), "Restoring preview");
    finder_pv_note_session_start(&pv, 460500, true);
    set_now(&f, &h, 460600);
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_RESTORING_PREVIEW);
    note_live_frame(&pv, 460800, "restored-1", 200.0f, "live");
    set_now(&f, &h, 461000);
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_READY);
}

static void test_usb_reconnect_and_stale_host(void)
{
    finder_diag_facts_t f = base_facts();
    finder_diag_host_t h;
    finder_diag_host_clear(&h);
    finder_diag_host_t in = base_host(f.now_ms);
    CHECK(finder_diag_host_apply(&h, &in) == true);   /* first sample */
    CHECK(h.valid);
    CHECK(finder_diag_host_fresh(&h, f.now_ms));

    /* Same epoch: normal refresh, no reset. */
    in.received_ms = f.now_ms - 500;
    CHECK(finder_diag_host_apply(&h, &in) == false);

    /* New transport epoch (USB reconnect): all previous fields are replaced,
     * never merged; absent fields stay empty/unknown. */
    in.transport_epoch = 8;
    in.received_ms = f.now_ms;
    strcpy(in.gateway_status, "unknown");
    in.gateway_build[0] = '\0';
    strcpy(in.adapter_status, "unknown");
    in.adapter_build[0] = '\0';
    strcpy(in.camera_status, "unknown");
    in.camera_name[0] = '\0';
    strcpy(in.last_error_category, "gateway_unavailable");
    CHECK(finder_diag_host_apply(&h, &in) == true);
    CHECK(h.transport_epoch == 8);
    CHECK(strcmp(h.gateway_build, "") == 0);
    CHECK(strcmp(h.adapter_build, "") == 0);
    CHECK(strcmp(h.adapter_status, "unknown") == 0);
    CHECK(strcmp(h.last_error_category, "gateway_unavailable") == 0);
    CHECK(strcmp(h.relay_status, "ready") == 0);      /* provided in this reply */

    /* Protocol version 0 (old/unsupported reply) is ignored. */
    finder_diag_host_t bad = in;
    bad.protocol_version = 0;
    bad.transport_epoch = 99;
    CHECK(finder_diag_host_apply(&h, &bad) == false);
    CHECK(h.transport_epoch == 8);

    /* Stale host snapshot: host layers become Unknown, never "offline". */
    f.now_ms = 100000 + 40000;
    strcpy(h.gateway_status, "unavailable");
    strcpy(h.adapter_status, "unavailable");
    h.received_ms = 100000;
    f.last_usb_rx_ms = f.now_ms - 1000;
    f.last_auth_ok_ms = f.now_ms - 1000;
    f.camera_updated_ms = f.now_ms - 1000;
    finder_preview_health_t pv;
    finder_pv_init(&pv);
    finder_diag_report_t r;
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(!r.host_fresh);
    CHECK(r.layers[FINDER_DIAG_LAYER_GATEWAY].state == FINDER_DIAG_ST_UNKNOWN);
    CHECK(r.layers[FINDER_DIAG_LAYER_ADAPTER].state == FINDER_DIAG_ST_UNKNOWN);
    CHECK(r.primary == FINDER_PRIMARY_HOST_CONNECTED);

    /* USB silence: Reconnecting, downstream stays Unknown (not frozen). */
    f.now_ms = 130000;
    f.last_usb_rx_ms = 110000;
    finder_diag_compute(&f, &h, &pv, false, &r);
    CHECK(r.primary == FINDER_PRIMARY_RECONNECTING);
    CHECK(r.primary_recovering);
    CHECK_STR(finder_diag_primary_text(r.primary), "Reconnecting...");
    CHECK(r.layers[FINDER_DIAG_LAYER_USB].state == FINDER_DIAG_ST_RECOVERING);
    CHECK(r.layers[FINDER_DIAG_LAYER_USB].confirmed == false);
    CHECK(r.layers[FINDER_DIAG_LAYER_GATEWAY].state == FINDER_DIAG_ST_UNKNOWN);
    CHECK(r.layers[FINDER_DIAG_LAYER_AUTH].state == FINDER_DIAG_ST_UNKNOWN);
    CHECK(r.layers[FINDER_DIAG_LAYER_PREVIEW].state == FINDER_DIAG_ST_UNKNOWN);
    CHECK(r.preview.state == FINDER_PVSTATE_UNKNOWN);
}

static void test_message_priority(void)
{
    CHECK(finder_msg_should_replace(FINDER_MSG_PRIO_NONE, FINDER_MSG_PRIO_INFO));
    CHECK(finder_msg_should_replace(FINDER_MSG_PRIO_OPERATION, FINDER_MSG_PRIO_OPERATION));
    /* High priority error is never overwritten by ordinary feedback. */
    CHECK(!finder_msg_should_replace(FINDER_MSG_PRIO_ASSIST, FINDER_MSG_PRIO_OPERATION));
    CHECK(!finder_msg_should_replace(FINDER_MSG_PRIO_ASSIST, FINDER_MSG_PRIO_PREVIEW));
    CHECK(!finder_msg_should_replace(FINDER_MSG_PRIO_AUTH, FINDER_MSG_PRIO_USB));
    CHECK(!finder_msg_should_replace(FINDER_MSG_PRIO_USB, FINDER_MSG_PRIO_OPERATION));
    CHECK(finder_msg_should_replace(FINDER_MSG_PRIO_PREVIEW, FINDER_MSG_PRIO_HOST));
    CHECK(finder_msg_should_clear(FINDER_MSG_PRIO_PREVIEW, FINDER_MSG_PRIO_HOST));
    CHECK(!finder_msg_should_clear(FINDER_MSG_PRIO_ASSIST, FINDER_MSG_PRIO_HOST));
    CHECK(finder_msg_should_clear(FINDER_MSG_PRIO_ASSIST, FINDER_MSG_PRIO_ASSIST));
    CHECK(!finder_msg_should_clear(FINDER_MSG_PRIO_NONE, FINDER_MSG_PRIO_ASSIST));
}

int main(void)
{
    test_power_only_and_usb_connected();
    test_pairing_auth_and_old_relay();
    test_host_faults_do_not_assert_downstream();
    test_camera_states();
    test_preview_health();
    test_usb_reconnect_and_stale_host();
    test_message_priority();
    if (g_failures == 0) {
        printf("finder_diag: all checks passed\n");
        return 0;
    }
    printf("finder_diag: %d failure(s)\n", g_failures);
    return 1;
}
