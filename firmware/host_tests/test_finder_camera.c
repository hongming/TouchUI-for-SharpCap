/* Host test for firmware/main/finder_camera.c (Phase 12B camera list/state).
 * Pure C; no ESP-IDF required. */
#include <stdio.h>
#include <string.h>

#include "finder_camera.h"

static int g_failures = 0;

#define CHECK(cond) do { \
    if (!(cond)) { \
        printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
        g_failures++; \
    } \
} while (0)

static finder_camera_entry_t entry(int index, const char *name, const char *id,
                                   int selected)
{
    finder_camera_entry_t e;
    memset(&e, 0, sizeof(e));
    e.index = index;
    strncpy(e.device_name, name, sizeof(e.device_name) - 1);
    if (id != NULL && id[0] != '\0') {
        e.has_id = true;
        strncpy(e.device_id, id, sizeof(e.device_id) - 1);
    }
    e.selected = selected != 0;
    return e;
}

static void load_list(finder_camera_model_t *m, uint32_t seq,
                      const finder_camera_entry_t *e, int n,
                      const char *selected_name)
{
    finder_camera_list_begin(m, seq);
    CHECK(finder_camera_list_apply(m, seq, n, e, selected_name));
    CHECK(!m->list_loading);
    CHECK(m->list_loaded);
    CHECK(m->list_available);
}

static void test_empty_and_single(void)
{
    finder_camera_model_t m;
    finder_camera_init(&m);
    CHECK(m.phase == FINDER_CAM_PHASE_NO_CAMERA);
    finder_camera_list_begin(&m, 1);
    CHECK(finder_camera_list_apply(&m, 1, 0, NULL, NULL));
    CHECK(m.count == 0 && m.total_count == 0);
    CHECK(!m.selected_known);
    CHECK(finder_camera_last_used_entry(&m) == -1);
    CHECK(finder_camera_begin_confirm(&m, 0) == false);

    finder_camera_entry_t one = entry(0, "SharpCap Test Camera", "id-one", 0);
    load_list(&m, 2, &one, 1, NULL);
    CHECK(m.count == 1);
    CHECK(finder_camera_last_used_entry(&m) == -1);
    CHECK(finder_camera_begin_confirm(&m, 0));
    CHECK(m.phase == FINDER_CAM_PHASE_OPEN_CONFIRM);
    CHECK(m.target_index == 0);
    CHECK(strcmp(m.target_name, "SharpCap Test Camera") == 0);
    CHECK(m.target_has_id && strcmp(m.target_id, "id-one") == 0);
}

static void test_last_used_and_duplicates(void)
{
    finder_camera_model_t m;
    finder_camera_init(&m);
    finder_camera_entry_t list[4] = {
        entry(0, "ZWO ASI585MC", "aaa111", 0),
        entry(1, "SharpCap Test Camera", "bbb222", 0),
        entry(2, "ZWO ASI585MC", "ccc333", 0),
        entry(3, "Very Long Camera Name 012345678901234567890123456789012345678901234567890123456789012345678901234567890123456789", "ddd444", 0),
    };
    load_list(&m, 3, list, 4, NULL);

    finder_camera_pref_t p;
    finder_camera_pref_defaults(&p);
    p.valid = true;
    p.has_id = true;
    strcpy(p.device_id, "ccc333");
    strcpy(p.device_name, "ZWO ASI585MC");
    finder_camera_set_pref(&m, &p);
    /* Stable id disambiguates duplicate names. */
    CHECK(finder_camera_last_used_entry(&m) == 2);
    CHECK(finder_camera_display_entry(&m, 0) == 2);
    CHECK(finder_camera_display_entry(&m, 1) == 0);
    CHECK(finder_camera_display_entry(&m, 2) == 1);
    CHECK(finder_camera_display_entry(&m, 3) == 3);
    CHECK(finder_camera_display_pos(&m, 2) == 0);
    CHECK(finder_camera_display_pos(&m, 0) == 1);

    /* Name-only preference with duplicate names is ambiguous: no pin/auto-id. */
    finder_camera_pref_t q;
    finder_camera_pref_defaults(&q);
    q.valid = true;
    q.has_id = false;
    strcpy(q.device_name, "ZWO ASI585MC");
    finder_camera_set_pref(&m, &q);
    CHECK(finder_camera_last_used_entry(&m) == -1);
    CHECK(finder_camera_display_entry(&m, 0) == 0);

    /* Name-only preference with a unique name works. */
    strcpy(q.device_name, "SharpCap Test Camera");
    finder_camera_set_pref(&m, &q);
    CHECK(finder_camera_last_used_entry(&m) == 1);
    CHECK(finder_camera_display_entry(&m, 0) == 1);

    /* Long name is preserved and selectable. */
    finder_camera_pref_defaults(&q);
    q.valid = true;
    q.has_id = true;
    strcpy(q.device_id, "ddd444");
    strcpy(q.device_name, list[3].device_name);
    finder_camera_set_pref(&m, &q);
    CHECK(finder_camera_last_used_entry(&m) == 3);
    CHECK(finder_camera_begin_confirm(&m, 3));
    CHECK(strlen(m.target_name) == strlen(list[3].device_name));
    CHECK(strcmp(m.target_name, list[3].device_name) == 0);

    /* Absent last-used falls back to the normal list order. */
    finder_camera_pref_defaults(&q);
    q.valid = true;
    q.has_id = true;
    strcpy(q.device_id, "missing");
    strcpy(q.device_name, "Missing Camera");
    finder_camera_set_pref(&m, &q);
    CHECK(finder_camera_last_used_entry(&m) == -1);
    for (int i = 0; i < 4; i++) {
        CHECK(finder_camera_display_entry(&m, i) == i);
    }
}

static void test_pref_blob(void)
{
    finder_camera_pref_t p;
    finder_camera_pref_defaults(&p);
    p.valid = true;
    p.has_id = true;
    strcpy(p.device_name, "ZWO ASI585MC (long-ish name)");
    strcpy(p.device_id, "0123456789abcdef");
    uint8_t blob[FINDER_CAMERA_PREF_BLOB_SIZE];
    CHECK(finder_camera_pref_pack(&p, blob, sizeof(blob)) == sizeof(blob));
    finder_camera_pref_t out;
    CHECK(finder_camera_pref_unpack(blob, sizeof(blob), &out));
    CHECK(finder_camera_pref_equal(&p, &out));

    /* Corruption / truncation / corruption in payload is rejected. */
    blob[20] ^= 0x01;
    CHECK(!finder_camera_pref_unpack(blob, sizeof(blob), &out));
    CHECK(!out.valid);
    CHECK(finder_camera_pref_pack(&p, blob, sizeof(blob) - 1) == 0);
    CHECK(!finder_camera_pref_unpack(blob, sizeof(blob) - 1, &out));

    /* A cleared/default preference packs and unpacks safely. */
    finder_camera_pref_t empty;
    finder_camera_pref_defaults(&empty);
    CHECK(finder_camera_pref_pack(&empty, blob, sizeof(blob)) == sizeof(blob));
    CHECK(finder_camera_pref_unpack(blob, sizeof(blob), &out));
    CHECK(finder_camera_pref_equal(&empty, &out));
    CHECK(!out.valid);

    /* Name only (no id) round-trips and remains a name-only preference. */
    finder_camera_pref_defaults(&p);
    p.valid = true;
    strcpy(p.device_name, "Name only");
    CHECK(finder_camera_pref_pack(&p, blob, sizeof(blob)) == sizeof(blob));
    CHECK(finder_camera_pref_unpack(blob, sizeof(blob), &out));
    CHECK(out.valid && !out.has_id && strcmp(out.device_name, "Name only") == 0);
}

static void test_list_change_and_stale(void)
{
    finder_camera_model_t m;
    finder_camera_init(&m);
    finder_camera_entry_t a[2] = {
        entry(0, "Cam A", "ida", 0),
        entry(1, "Cam B", "idb", 0),
    };
    finder_camera_list_begin(&m, 10);
    CHECK(!finder_camera_list_apply(&m, 9, 2, a, NULL)); /* stale seq ignored */
    CHECK(m.count == 0 && m.list_loading);
    CHECK(finder_camera_list_apply(&m, 10, 2, a, NULL));
    CHECK(finder_camera_begin_confirm(&m, 1));
    uint32_t seq = 0;
    /* A changed list arrives before confirm: selection must be rejected. */
    finder_camera_entry_t b[2] = {
        entry(0, "Cam A", "ida", 0),
        entry(1, "Cam B renamed", "idb", 0),
    };
    load_list(&m, 11, b, 2, NULL);
    CHECK(!finder_camera_confirm_open(&m, &seq));
    CHECK(m.note[0] != '\0');
    CHECK(m.phase == FINDER_CAM_PHASE_OPEN_CONFIRM); /* still needs Cancel */

    /* Same-name replacement with a different stable id is rejected. */
    finder_camera_cancel_confirm(&m);
    CHECK(finder_camera_begin_confirm(&m, 1));
    /* Refreshing the list invalidates a pending confirmation even when the
     * entries look identical; the user re-confirms against the fresh list. */
    load_list(&m, 12, b, 2, NULL);
    CHECK(!finder_camera_confirm_open(&m, &seq));
    CHECK(finder_camera_begin_confirm(&m, 1));
    CHECK(finder_camera_confirm_open(&m, &seq));
    CHECK(seq == 1);
    CHECK(m.phase == FINDER_CAM_PHASE_OPEN_PENDING);

    /* A later list refresh with same index/name but different id must be
     * rejected by confirm validation if a new confirm is attempted. */
    finder_camera_clear_target(&m);
    finder_camera_note_ready(&m, "Cam B renamed", "idb");
    CHECK(m.phase == FINDER_CAM_PHASE_READY);
    finder_camera_entry_t c[2] = {
        entry(0, "Cam A", "ida", 0),
        entry(1, "Cam B renamed", "idb2", 0),
    };
    load_list(&m, 13, c, 2, NULL);
    CHECK(finder_camera_begin_confirm(&m, 1));
    CHECK(m.target_has_id && strcmp(m.target_id, "idb2") == 0);
    CHECK(finder_camera_target_identity_matches(&m, "Cam B renamed", "idb2"));
    CHECK(!finder_camera_target_identity_matches(&m, "Cam B renamed", "idb"));
    CHECK(!finder_camera_target_identity_matches(&m, "Cam A", "ida"));

    /* Double confirm is rejected: prevents rapid taps spawning duplicate opens. */
    CHECK(finder_camera_confirm_open(&m, &seq));
    uint32_t again = 0;
    CHECK(!finder_camera_confirm_open(&m, &again));
    CHECK(again == 0);

    /* Fail keeps an already-loaded list and marks loading done. */
    load_list(&m, 14, a, 2, NULL);
    finder_camera_list_begin(&m, 15);
    CHECK(!finder_camera_list_fail(&m, 14, "stale"));
    CHECK(m.list_loading);
    CHECK(finder_camera_list_fail(&m, 15, "timeout"));
    CHECK(!m.list_loading);
    CHECK(m.list_loaded && m.list_available && m.count == 2);
    CHECK(strcmp(m.list_error, "timeout") == 0);
}

static void test_truncation_and_selected(void)
{
    finder_camera_model_t m;
    finder_camera_init(&m);
    finder_camera_entry_t many[FINDER_CAMERA_MAX + 4];
    for (int i = 0; i < FINDER_CAMERA_MAX + 4; i++) {
        char name[64];
        snprintf(name, sizeof(name), "Camera %02d", i);
        char id[24];
        snprintf(id, sizeof(id), "id-%02d", i);
        many[i] = entry(100 + i, name, id, 0);
    }
    many[1].selected = true;
    load_list(&m, 1, many, FINDER_CAMERA_MAX + 4, "Camera 01");
    CHECK(m.count == FINDER_CAMERA_MAX);
    CHECK(m.total_count == FINDER_CAMERA_MAX + 4);
    CHECK(m.list_truncated);
    CHECK(m.selected_known);
    CHECK(m.selected_index == 101);
    CHECK(strcmp(m.selected_name, "Camera 01") == 0);
    CHECK(finder_camera_entry_is_selected_current(&m, 1));
    CHECK(!finder_camera_entry_is_selected_current(&m, 0));

    /* selected_name fallback when flags absent */
    for (int i = 0; i < 3; i++) {
        many[i].selected = false;
    }
    load_list(&m, 2, many, 3, "Camera 02");
    CHECK(m.selected_known && m.selected_index == 102);
}

static void test_identity_without_id(void)
{
    finder_camera_model_t m;
    finder_camera_init(&m);
    finder_camera_entry_t list[2] = {
        entry(0, "USB Camera", NULL, 0),
        entry(1, "Other", NULL, 0),
    };
    load_list(&m, 1, list, 2, NULL);
    CHECK(finder_camera_begin_confirm(&m, 0));
    CHECK(!m.target_has_id);
    CHECK(finder_camera_target_identity_matches(&m, "USB Camera", NULL));
    CHECK(finder_camera_target_identity_matches(&m, "USB Camera", ""));
    CHECK(!finder_camera_target_identity_matches(&m, "Other", NULL));
    /* Ambiguous duplicate names without ids may not confirm one as target. */
    finder_camera_cancel_confirm(&m);
    finder_camera_entry_t dup[2] = {
        entry(0, "USB Camera", NULL, 0),
        entry(1, "USB Camera", NULL, 0),
    };
    load_list(&m, 2, dup, 2, NULL);
    CHECK(finder_camera_begin_confirm(&m, 0));
    CHECK(!finder_camera_target_identity_matches(&m, "USB Camera", NULL));

    /* Target is no longer in a later list. */
    load_list(&m, 3, list, 2, NULL);
    CHECK(finder_camera_begin_confirm(&m, 0));
    finder_camera_entry_t only[1] = { entry(0, "Other", NULL, 0) };
    load_list(&m, 4, only, 1, NULL);
    CHECK(!finder_camera_target_still_in_list(&m));
}

static void test_retry_after_unconfirmed(void)
{
    finder_camera_model_t m;
    finder_camera_init(&m);
    finder_camera_entry_t list[2] = {
        entry(5, "SharpCap Test Camera", "id-test", 0),
        entry(9, "ZWO ASI585MC", "id-real", 0),
    };
    load_list(&m, 1, list, 2, NULL);
    CHECK(finder_camera_begin_confirm(&m, 1));
    uint32_t seq = 0;
    CHECK(finder_camera_confirm_open(&m, &seq));
    finder_camera_note_unconfirmed(&m, "timeout");
    /* Retry must re-validate the retained identity against a refreshed list
     * and reject if the identity disappeared or became ambiguous. */
    finder_camera_entry_t changed[2] = {
        entry(5, "SharpCap Test Camera", "id-test", 0),
        entry(9, "ZWO ASI585MC", "id-other", 0),
    };
    load_list(&m, 2, changed, 2, NULL);
    uint32_t retry_seq = 0;
    CHECK(!finder_camera_prepare_retry(&m, &retry_seq));
    CHECK(m.phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED);
    load_list(&m, 3, list, 2, NULL);
    CHECK(finder_camera_prepare_retry(&m, &retry_seq));
    CHECK(retry_seq == 2);
    CHECK(m.phase == FINDER_CAM_PHASE_OPEN_PENDING);
    CHECK(m.target_has_id && strcmp(m.target_id, "id-real") == 0);
    CHECK(m.target_index == 9);
}

static void test_phases_pref_mount(void)
{
    finder_camera_model_t m;
    finder_camera_init(&m);
    finder_camera_entry_t list[2] = {
        entry(0, "Cam A", "ida", 1),
        entry(1, "Cam B", "idb", 0),
    };
    load_list(&m, 1, list, 2, NULL);
    finder_camera_note_list_ready(&m);
    CHECK(m.phase == FINDER_CAM_PHASE_LIST_READY);
    CHECK(finder_camera_begin_confirm(&m, 1));
    uint32_t seq = 0;
    CHECK(finder_camera_confirm_open(&m, &seq));
    finder_camera_note_selected(&m);
    CHECK(m.phase == FINDER_CAM_PHASE_CAMERA_SELECTED);
    finder_camera_pref_t pref;
    CHECK(finder_camera_pref_from_target(&m, &pref));
    CHECK(pref.valid && pref.has_id && strcmp(pref.device_id, "idb") == 0);
    CHECK(strcmp(pref.device_name, "Cam B") == 0);
    finder_camera_note_waiting_frame(&m);
    CHECK(m.phase == FINDER_CAM_PHASE_WAITING_FOR_FRAME);
    finder_camera_note_ready(&m, "Cam B", "idb");
    CHECK(m.phase == FINDER_CAM_PHASE_READY);
    CHECK(m.selected_known && m.selected_index == 1);
    CHECK(strcmp(m.selected_name, "Cam B") == 0);
    CHECK(!m.entries[0].selected && m.entries[1].selected);
    CHECK(!m.target_valid);

    finder_camera_note_no_camera(&m);
    CHECK(m.phase == FINDER_CAM_PHASE_NO_CAMERA);
    CHECK(!m.selected_known && m.selected_index == -1);

    /* Unconfirmed retains the target identity and can be retried manually. */
    CHECK(finder_camera_begin_confirm(&m, 1));
    finder_camera_note_unconfirmed(&m, "timeout");
    CHECK(m.phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED);
    CHECK(m.target_valid && strcmp(m.target_name, "Cam B") == 0);
    CHECK(finder_camera_target_identity_matches(&m, "Cam B", "idb"));
    finder_camera_note_failed(&m, "busy");
    CHECK(m.phase == FINDER_CAM_PHASE_ERROR);
    CHECK(strcmp(m.note, "busy") == 0);
    finder_camera_note_waiting_frame(&m);
    finder_camera_note_ready(&m, "Cam B", "idb");
    CHECK(m.phase == FINDER_CAM_PHASE_READY);

    CHECK(finder_camera_classify_mount(false, true, 1) == FINDER_MOUNT_UNKNOWN);
    CHECK(finder_camera_classify_mount(true, false, 1) == FINDER_MOUNT_UNAVAILABLE);
    CHECK(finder_camera_classify_mount(true, true, 1) == FINDER_MOUNT_CONNECTED);
    CHECK(finder_camera_classify_mount(true, true, 0) == FINDER_MOUNT_NOT_CONNECTED);
    CHECK(finder_camera_classify_mount(true, true, -1) == FINDER_MOUNT_UNKNOWN);
    CHECK(strcmp(finder_camera_mount_state_text(FINDER_MOUNT_CONNECTED), "CONNECTED") == 0);
    CHECK(strcmp(finder_camera_mount_state_text(FINDER_MOUNT_NOT_CONNECTED), "NOT CONNECTED") == 0);
    CHECK(strcmp(finder_camera_mount_state_text(FINDER_MOUNT_UNAVAILABLE), "UNAVAILABLE") == 0);
    CHECK(strcmp(finder_camera_mount_state_text(FINDER_MOUNT_UNKNOWN), "UNKNOWN") == 0);
    CHECK(strcmp(finder_camera_mount_state_text(FINDER_MOUNT_CHECKING), "CHECKING") == 0);
}

int main(void)
{
    test_empty_and_single();
    test_last_used_and_duplicates();
    test_pref_blob();
    test_list_change_and_stale();
    test_truncation_and_selected();
    test_identity_without_id();
    test_retry_after_unconfirmed();
    test_phases_pref_mount();
    if (g_failures) {
        printf("%d failure(s)\n", g_failures);
        return 1;
    }
    printf("finder_camera host tests OK\n");
    return 0;
}
