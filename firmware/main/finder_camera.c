#include "finder_camera.h"

#include <string.h>

static const uint8_t CAMERA_PREF_MAGIC[4] = {'F', 'C', 'A', 'M'};
static const uint8_t CAMERA_PREF_FLAG_VALID = 0x01u;
static const uint8_t CAMERA_PREF_FLAG_HAS_ID = 0x02u;

static void copy_text(char *dst, size_t cap, const char *src)
{
    if (dst == NULL || cap == 0) {
        return;
    }
    if (src == NULL) {
        dst[0] = '\0';
        return;
    }
    size_t i = 0;
    for (; i + 1 < cap && src[i] != '\0'; i++) {
        dst[i] = src[i];
    }
    dst[i] = '\0';
}

static size_t bounded_len(const char *text, size_t cap)
{
    size_t n = 0;
    if (text == NULL || cap == 0) {
        return 0;
    }
    while (n < cap && text[n] != '\0') {
        n++;
    }
    return n;
}

static uint32_t crc32_ieee(const uint8_t *data, size_t len)
{
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int b = 0; b < 8; b++) {
            crc = (crc >> 1) ^ (0xEDB88320u & (uint32_t)(-(int32_t)(crc & 1u)));
        }
    }
    return ~crc;
}

static void pref_defaults(finder_camera_pref_t *p)
{
    if (p == NULL) {
        return;
    }
    memset(p, 0, sizeof(*p));
}

static void clear_target(finder_camera_model_t *m)
{
    if (m == NULL) {
        return;
    }
    m->target_valid = false;
    m->target_entry_pos = -1;
    m->target_index = -1;
    m->target_list_generation = 0;
    m->target_name[0] = '\0';
    m->target_id[0] = '\0';
    m->target_has_id = false;
}

static bool entry_matches_target(const finder_camera_model_t *m, int pos)
{
    if (m == NULL || !m->target_valid || pos < 0 || pos >= m->count) {
        return false;
    }
    const finder_camera_entry_t *e = &m->entries[pos];
    if (e->index != m->target_index || strcmp(e->device_name, m->target_name) != 0) {
        return false;
    }
    if (m->target_has_id) {
        return e->has_id && strcmp(e->device_id, m->target_id) == 0;
    }
    return true;
}

void finder_camera_init(finder_camera_model_t *m)
{
    if (m == NULL) {
        return;
    }
    memset(m, 0, sizeof(*m));
    m->phase = FINDER_CAM_PHASE_NO_CAMERA;
    m->selected_index = -1;
    m->target_entry_pos = -1;
    m->target_index = -1;
    pref_defaults(&m->pref);
}

/* ---- last-used preference ------------------------------------------------- */

void finder_camera_pref_defaults(finder_camera_pref_t *p)
{
    pref_defaults(p);
}

bool finder_camera_pref_sanitize(finder_camera_pref_t *p)
{
    if (p == NULL) {
        return false;
    }
    if (!p->valid) {
        p->valid = false;
        p->has_id = false;
        p->device_name[0] = '\0';
        p->device_id[0] = '\0';
        return true;
    }
    if (p->device_name[0] == '\0') {
        pref_defaults(p);
        return true;
    }
    p->device_name[FINDER_CAMERA_NAME_MAX - 1] = '\0';
    if (!p->has_id || p->device_id[0] == '\0') {
        p->has_id = false;
        p->device_id[0] = '\0';
    } else {
        p->device_id[FINDER_CAMERA_ID_MAX - 1] = '\0';
    }
    return true;
}

bool finder_camera_pref_equal(const finder_camera_pref_t *a,
                              const finder_camera_pref_t *b)
{
    if (a == NULL || b == NULL) {
        return a == b;
    }
    if (a->valid != b->valid) {
        return false;
    }
    if (!a->valid) {
        return true;
    }
    if (a->has_id != b->has_id) {
        return false;
    }
    if (strcmp(a->device_name, b->device_name) != 0) {
        return false;
    }
    if (a->has_id && strcmp(a->device_id, b->device_id) != 0) {
        return false;
    }
    return true;
}

size_t finder_camera_pref_pack(const finder_camera_pref_t *p, uint8_t *out,
                               size_t cap)
{
    if (out == NULL || cap < FINDER_CAMERA_PREF_BLOB_SIZE) {
        return 0;
    }
    finder_camera_pref_t v;
    if (p == NULL) {
        pref_defaults(&v);
    } else {
        v = *p;
        finder_camera_pref_sanitize(&v);
    }
    memset(out, 0, FINDER_CAMERA_PREF_BLOB_SIZE);
    memcpy(out, CAMERA_PREF_MAGIC, 4);
    out[4] = FINDER_CAMERA_PREF_VERSION;
    uint8_t flags = 0;
    if (v.valid && v.device_name[0] != '\0') {
        flags |= CAMERA_PREF_FLAG_VALID;
    }
    if ((flags & CAMERA_PREF_FLAG_VALID) && v.has_id && v.device_id[0] != '\0') {
        flags |= CAMERA_PREF_FLAG_HAS_ID;
    }
    out[5] = flags;
    size_t name_len = (flags & CAMERA_PREF_FLAG_VALID)
                          ? bounded_len(v.device_name, FINDER_CAMERA_NAME_MAX - 1)
                          : 0;
    size_t id_len = (flags & CAMERA_PREF_FLAG_HAS_ID)
                        ? bounded_len(v.device_id, FINDER_CAMERA_ID_MAX - 1)
                        : 0;
    out[6] = (uint8_t)name_len;
    out[7] = (uint8_t)id_len;
    if (name_len > 0) {
        memcpy(out + 8, v.device_name, name_len);
    }
    if (id_len > 0) {
        memcpy(out + 8 + FINDER_CAMERA_NAME_MAX, v.device_id, id_len);
    }
    uint32_t crc = crc32_ieee(out, 160);
    out[160] = (uint8_t)(crc & 0xFFu);
    out[161] = (uint8_t)((crc >> 8) & 0xFFu);
    out[162] = (uint8_t)((crc >> 16) & 0xFFu);
    out[163] = (uint8_t)((crc >> 24) & 0xFFu);
    return FINDER_CAMERA_PREF_BLOB_SIZE;
}

bool finder_camera_pref_unpack(const uint8_t *blob, size_t len,
                               finder_camera_pref_t *out)
{
    if (out == NULL) {
        return false;
    }
    pref_defaults(out);
    if (blob == NULL || len != FINDER_CAMERA_PREF_BLOB_SIZE ||
        memcmp(blob, CAMERA_PREF_MAGIC, 4) != 0 ||
        blob[4] != FINDER_CAMERA_PREF_VERSION) {
        return false;
    }
    uint32_t stored_crc = (uint32_t)blob[160] | ((uint32_t)blob[161] << 8) |
                          ((uint32_t)blob[162] << 16) | ((uint32_t)blob[163] << 24);
    if (stored_crc != crc32_ieee(blob, 160)) {
        return false;
    }
    uint8_t flags = blob[5];
    if ((flags & ~(CAMERA_PREF_FLAG_VALID | CAMERA_PREF_FLAG_HAS_ID)) != 0) {
        return false;
    }
    if (!(flags & CAMERA_PREF_FLAG_VALID)) {
        return true;
    }
    size_t name_len = blob[6];
    size_t id_len = blob[7];
    if (name_len == 0 || name_len >= FINDER_CAMERA_NAME_MAX) {
        return false;
    }
    if ((flags & CAMERA_PREF_FLAG_HAS_ID) && (id_len == 0 || id_len >= FINDER_CAMERA_ID_MAX)) {
        return false;
    }
    if (!(flags & CAMERA_PREF_FLAG_HAS_ID) && id_len != 0) {
        return false;
    }
    finder_camera_pref_t p;
    pref_defaults(&p);
    p.valid = true;
    memcpy(p.device_name, blob + 8, name_len);
    p.device_name[name_len] = '\0';
    if (flags & CAMERA_PREF_FLAG_HAS_ID) {
        p.has_id = true;
        memcpy(p.device_id, blob + 8 + FINDER_CAMERA_NAME_MAX, id_len);
        p.device_id[id_len] = '\0';
    }
    finder_camera_pref_sanitize(&p);
    *out = p;
    return true;
}

void finder_camera_set_pref(finder_camera_model_t *m,
                            const finder_camera_pref_t *p)
{
    if (m == NULL) {
        return;
    }
    if (p == NULL) {
        pref_defaults(&m->pref);
        return;
    }
    m->pref = *p;
    finder_camera_pref_sanitize(&m->pref);
}

/* ---- camera list ---------------------------------------------------------- */

void finder_camera_list_begin(finder_camera_model_t *m, uint32_t req_seq)
{
    if (m == NULL) {
        return;
    }
    m->list_req_seq = req_seq;
    m->list_loading = true;
    m->list_error[0] = '\0';
}

bool finder_camera_list_apply(finder_camera_model_t *m, uint32_t req_seq,
                              int count, const finder_camera_entry_t *entries,
                              const char *selected_name)
{
    if (m == NULL || req_seq != m->list_req_seq || count < 0) {
        return false;
    }
    if (count > 0 && entries == NULL) {
        return false;
    }
    static finder_camera_entry_t parsed[FINDER_CAMERA_MAX];
    memset(parsed, 0, sizeof(parsed));
    int kept = 0;
    for (int i = 0; i < count && kept < FINDER_CAMERA_MAX; i++) {
        const finder_camera_entry_t *src = &entries[i];
        if (src->device_name[0] == '\0') {
            continue;
        }
        finder_camera_entry_t *dst = &parsed[kept++];
        dst->index = src->index;
        copy_text(dst->device_name, sizeof(dst->device_name), src->device_name);
        dst->has_id = src->has_id && src->device_id[0] != '\0';
        if (dst->has_id) {
            copy_text(dst->device_id, sizeof(dst->device_id), src->device_id);
        } else {
            dst->device_id[0] = '\0';
        }
        dst->selected = src->selected;
    }
    memcpy(m->entries, parsed, sizeof(parsed));
    m->count = kept;
    m->total_count = count;
    m->list_truncated = count > FINDER_CAMERA_MAX;
    m->list_loading = false;
    m->list_loaded = true;
    m->list_available = true;
    m->list_error[0] = '\0';
    m->list_generation++;
    m->selected_known = false;
    m->selected_index = -1;
    m->selected_name[0] = '\0';
    m->selected_has_id = false;
    m->selected_device_id[0] = '\0';
    for (int i = 0; i < kept; i++) {
        if (m->entries[i].selected) {
            m->selected_known = true;
            m->selected_index = m->entries[i].index;
            copy_text(m->selected_name, sizeof(m->selected_name), m->entries[i].device_name);
            m->selected_has_id = m->entries[i].has_id;
            if (m->selected_has_id) {
                copy_text(m->selected_device_id, sizeof(m->selected_device_id),
                          m->entries[i].device_id);
            }
            break;
        }
    }
    if (!m->selected_known && selected_name != NULL && selected_name[0] != '\0') {
        m->selected_known = true;
        copy_text(m->selected_name, sizeof(m->selected_name), selected_name);
        for (int i = 0; i < kept; i++) {
            if (strcmp(m->entries[i].device_name, selected_name) == 0) {
                m->selected_index = m->entries[i].index;
                m->selected_has_id = m->entries[i].has_id;
                if (m->selected_has_id) {
                    copy_text(m->selected_device_id, sizeof(m->selected_device_id),
                              m->entries[i].device_id);
                }
                break;
            }
        }
    }
    return true;
}

bool finder_camera_list_fail(finder_camera_model_t *m, uint32_t req_seq,
                             const char *error)
{
    if (m == NULL || req_seq != m->list_req_seq) {
        return false;
    }
    m->list_loading = false;
    if (!m->list_loaded) {
        m->list_available = false;
    }
    copy_text(m->list_error, sizeof(m->list_error),
              (error != NULL && error[0] != '\0') ? error : "Camera list unavailable");
    return true;
}

int finder_camera_last_used_entry(const finder_camera_model_t *m)
{
    if (m == NULL || !m->pref.valid || m->count <= 0) {
        return -1;
    }
    int match = -1;
    int matches = 0;
    if (m->pref.has_id && m->pref.device_id[0] != '\0') {
        for (int i = 0; i < m->count; i++) {
            if (m->entries[i].has_id &&
                strcmp(m->entries[i].device_id, m->pref.device_id) == 0) {
                match = i;
                matches++;
            }
        }
    } else {
        for (int i = 0; i < m->count; i++) {
            if (strcmp(m->entries[i].device_name, m->pref.device_name) == 0) {
                match = i;
                matches++;
            }
        }
    }
    return matches == 1 ? match : -1;
}

int finder_camera_display_entry(const finder_camera_model_t *m, int display_pos)
{
    if (m == NULL || display_pos < 0 || display_pos >= m->count) {
        return -1;
    }
    int last = finder_camera_last_used_entry(m);
    if (last < 0) {
        return display_pos;
    }
    if (display_pos == 0) {
        return last;
    }
    int seen = 0;
    for (int i = 0; i < m->count; i++) {
        if (i == last) {
            continue;
        }
        if (seen == display_pos - 1) {
            return i;
        }
        seen++;
    }
    return -1;
}

int finder_camera_display_pos(const finder_camera_model_t *m, int entry_pos)
{
    if (m == NULL || entry_pos < 0 || entry_pos >= m->count) {
        return -1;
    }
    for (int d = 0; d < m->count; d++) {
        if (finder_camera_display_entry(m, d) == entry_pos) {
            return d;
        }
    }
    return -1;
}

/* ---- selection flow ------------------------------------------------------- */

bool finder_camera_begin_confirm(finder_camera_model_t *m, int entry_pos)
{
    if (m == NULL || !m->list_loaded || entry_pos < 0 || entry_pos >= m->count) {
        return false;
    }
    const finder_camera_entry_t *e = &m->entries[entry_pos];
    if (e->device_name[0] == '\0') {
        return false;
    }
    clear_target(m);
    m->target_valid = true;
    m->target_entry_pos = entry_pos;
    m->target_index = e->index;
    m->target_list_generation = m->list_generation;
    copy_text(m->target_name, sizeof(m->target_name), e->device_name);
    m->target_has_id = e->has_id && e->device_id[0] != '\0';
    if (m->target_has_id) {
        copy_text(m->target_id, sizeof(m->target_id), e->device_id);
    } else {
        m->target_id[0] = '\0';
    }
    m->phase = FINDER_CAM_PHASE_OPEN_CONFIRM;
    m->note[0] = '\0';
    return true;
}

void finder_camera_cancel_confirm(finder_camera_model_t *m)
{
    if (m == NULL) {
        return;
    }
    clear_target(m);
    m->note[0] = '\0';
    if (m->phase == FINDER_CAM_PHASE_OPEN_CONFIRM || m->phase == FINDER_CAM_PHASE_ERROR) {
        m->phase = m->list_loaded ? FINDER_CAM_PHASE_LIST_READY
                                  : FINDER_CAM_PHASE_NO_CAMERA;
    }
}

bool finder_camera_confirm_open(finder_camera_model_t *m, uint32_t *seq_out)
{
    if (m == NULL || m->phase != FINDER_CAM_PHASE_OPEN_CONFIRM ||
        !m->target_valid || m->list_generation != m->target_list_generation ||
        !entry_matches_target(m, m->target_entry_pos)) {
        if (m != NULL) {
            copy_text(m->note, sizeof(m->note),
                      "Camera list changed; refresh the list and try again");
        }
        return false;
    }
    m->open_seq++;
    m->phase = FINDER_CAM_PHASE_OPEN_PENDING;
    m->note[0] = '\0';
    if (seq_out != NULL) {
        *seq_out = m->open_seq;
    }
    return true;
}

bool finder_camera_prepare_retry(finder_camera_model_t *m, uint32_t *seq_out)
{
    if (m == NULL || !m->target_valid ||
        (m->phase != FINDER_CAM_PHASE_OPEN_UNCONFIRMED &&
         m->phase != FINDER_CAM_PHASE_ERROR)) {
        return false;
    }
    int match = -1;
    int matches = 0;
    if (m->target_has_id && m->target_id[0] != '\0') {
        for (int i = 0; i < m->count; i++) {
            const finder_camera_entry_t *e = &m->entries[i];
            if (e->has_id && strcmp(e->device_id, m->target_id) == 0) {
                match = i;
                matches++;
            }
        }
    } else {
        for (int i = 0; i < m->count; i++) {
            if (strcmp(m->entries[i].device_name, m->target_name) == 0) {
                match = i;
                matches++;
            }
        }
    }
    if (matches != 1 || match < 0) {
        copy_text(m->note, sizeof(m->note),
                  "Camera is no longer uniquely listed; refresh and choose again");
        return false;
    }
    const finder_camera_entry_t *e = &m->entries[match];
    m->target_entry_pos = match;
    m->target_index = e->index;
    m->target_name[0] = '\0';
    copy_text(m->target_name, sizeof(m->target_name), e->device_name);
    m->target_has_id = e->has_id && e->device_id[0] != '\0';
    if (m->target_has_id) {
        copy_text(m->target_id, sizeof(m->target_id), e->device_id);
    } else {
        m->target_id[0] = '\0';
    }
    m->target_list_generation = m->list_generation;
    m->phase = FINDER_CAM_PHASE_OPEN_CONFIRM;
    return finder_camera_confirm_open(m, seq_out);
}

void finder_camera_note_selected(finder_camera_model_t *m)
{
    if (m == NULL) {
        return;
    }
    m->phase = FINDER_CAM_PHASE_CAMERA_SELECTED;
    m->note[0] = '\0';
}

void finder_camera_note_unconfirmed(finder_camera_model_t *m, const char *note)
{
    if (m == NULL) {
        return;
    }
    m->phase = FINDER_CAM_PHASE_OPEN_UNCONFIRMED;
    copy_text(m->note, sizeof(m->note),
              (note != NULL && note[0] != '\0') ? note
                                                : "Camera state unconfirmed; retry");
}

void finder_camera_note_failed(finder_camera_model_t *m, const char *note)
{
    if (m == NULL) {
        return;
    }
    m->phase = FINDER_CAM_PHASE_ERROR;
    copy_text(m->note, sizeof(m->note),
              (note != NULL && note[0] != '\0') ? note : "Camera request failed");
}

void finder_camera_note_waiting_frame(finder_camera_model_t *m)
{
    if (m == NULL) {
        return;
    }
    m->phase = FINDER_CAM_PHASE_WAITING_FOR_FRAME;
    m->note[0] = '\0';
    if (m->target_valid && m->target_name[0] != '\0') {
        m->selected_known = true;
        copy_text(m->selected_name, sizeof(m->selected_name), m->target_name);
        m->selected_has_id = m->target_has_id && m->target_id[0] != '\0';
        copy_text(m->selected_device_id, sizeof(m->selected_device_id),
                  m->selected_has_id ? m->target_id : "");
        m->selected_index = m->target_index;
        for (int i = 0; i < m->count; i++) {
            finder_camera_entry_t *e = &m->entries[i];
            bool match = m->selected_has_id
                             ? (e->has_id && strcmp(e->device_id, m->selected_device_id) == 0)
                             : (strcmp(e->device_name, m->selected_name) == 0);
            e->selected = match;
        }
    }
}

void finder_camera_note_ready(finder_camera_model_t *m, const char *name,
                              const char *device_id)
{
    if (m == NULL) {
        return;
    }
    m->phase = FINDER_CAM_PHASE_READY;
    m->note[0] = '\0';
    m->selected_known = (name != NULL && name[0] != '\0');
    copy_text(m->selected_name, sizeof(m->selected_name), name);
    m->selected_index = -1;
    bool have_id = device_id != NULL && device_id[0] != '\0';
    m->selected_has_id = have_id;
    copy_text(m->selected_device_id, sizeof(m->selected_device_id),
              have_id ? device_id : "");
    for (int i = 0; i < m->count; i++) {
        finder_camera_entry_t *e = &m->entries[i];
        bool match;
        if (have_id) {
            match = e->has_id && strcmp(e->device_id, device_id) == 0 &&
                    (name == NULL || name[0] == '\0' || strcmp(e->device_name, name) == 0);
        } else {
            match = name != NULL && strcmp(e->device_name, name) == 0;
        }
        e->selected = match;
        if (match && m->selected_index < 0) {
            m->selected_index = e->index;
        }
    }
    if (!m->selected_known && m->selected_index >= 0) {
        m->selected_known = true;
        for (int i = 0; i < m->count; i++) {
            if (m->entries[i].index == m->selected_index) {
                copy_text(m->selected_name, sizeof(m->selected_name),
                          m->entries[i].device_name);
                break;
            }
        }
    }
    clear_target(m);
}

void finder_camera_note_no_camera(finder_camera_model_t *m)
{
    if (m == NULL) {
        return;
    }
    if (m->phase == FINDER_CAM_PHASE_OPEN_PENDING ||
        m->phase == FINDER_CAM_PHASE_OPEN_UNCONFIRMED ||
        m->phase == FINDER_CAM_PHASE_CAMERA_SELECTED ||
        m->phase == FINDER_CAM_PHASE_WAITING_FOR_FRAME) {
        return;
    }
    m->phase = FINDER_CAM_PHASE_NO_CAMERA;
    m->selected_known = false;
    m->selected_index = -1;
    m->selected_name[0] = '\0';
    m->selected_has_id = false;
    m->selected_device_id[0] = '\0';
}

void finder_camera_note_list_loading(finder_camera_model_t *m)
{
    if (m == NULL) {
        return;
    }
    if (m->phase != FINDER_CAM_PHASE_OPEN_PENDING &&
        m->phase != FINDER_CAM_PHASE_OPEN_UNCONFIRMED &&
        m->phase != FINDER_CAM_PHASE_CAMERA_SELECTED &&
        m->phase != FINDER_CAM_PHASE_WAITING_FOR_FRAME &&
        m->phase != FINDER_CAM_PHASE_READY) {
        m->phase = FINDER_CAM_PHASE_LIST_LOADING;
    }
}

void finder_camera_note_list_ready(finder_camera_model_t *m)
{
    if (m == NULL) {
        return;
    }
    if (m->phase != FINDER_CAM_PHASE_OPEN_PENDING &&
        m->phase != FINDER_CAM_PHASE_OPEN_UNCONFIRMED &&
        m->phase != FINDER_CAM_PHASE_CAMERA_SELECTED &&
        m->phase != FINDER_CAM_PHASE_WAITING_FOR_FRAME &&
        m->phase != FINDER_CAM_PHASE_READY) {
        m->phase = FINDER_CAM_PHASE_LIST_READY;
    }
}

void finder_camera_clear_target(finder_camera_model_t *m)
{
    clear_target(m);
}

bool finder_camera_target_still_in_list(const finder_camera_model_t *m)
{
    if (m == NULL || !m->target_valid || !m->list_loaded) {
        return false;
    }
    for (int i = 0; i < m->count; i++) {
        const finder_camera_entry_t *e = &m->entries[i];
        if (e->index != m->target_index || strcmp(e->device_name, m->target_name) != 0) {
            continue;
        }
        if (m->target_has_id) {
            return e->has_id && strcmp(e->device_id, m->target_id) == 0;
        }
        return true;
    }
    return false;
}

bool finder_camera_target_identity_matches(const finder_camera_model_t *m,
                                           const char *name,
                                           const char *device_id)
{
    if (m == NULL || !m->target_valid || name == NULL || name[0] == '\0') {
        return false;
    }
    if (strcmp(name, m->target_name) != 0) {
        return false;
    }
    if (m->target_has_id) {
        return device_id != NULL && device_id[0] != '\0' &&
               strcmp(device_id, m->target_id) == 0;
    }
    /* Without a stable id, never confirm an ambiguous same-name selection. */
    int same_name = 0;
    for (int i = 0; i < m->count; i++) {
        if (strcmp(m->entries[i].device_name, name) == 0) {
            same_name++;
        }
    }
    if (same_name > 1) {
        return false;
    }
    if (device_id != NULL && device_id[0] != '\0') {
        /* Current camera reports an id; make sure it belongs to this target. */
        for (int i = 0; i < m->count; i++) {
            const finder_camera_entry_t *e = &m->entries[i];
            if (strcmp(e->device_name, name) == 0 && e->has_id &&
                strcmp(e->device_id, device_id) != 0) {
                return false;
            }
        }
    }
    return true;
}

bool finder_camera_pref_from_target(const finder_camera_model_t *m,
                                    finder_camera_pref_t *out)
{
    if (out == NULL) {
        return false;
    }
    pref_defaults(out);
    if (m == NULL || !m->target_valid || m->target_name[0] == '\0') {
        return false;
    }
    out->valid = true;
    out->has_id = m->target_has_id && m->target_id[0] != '\0';
    copy_text(out->device_name, sizeof(out->device_name), m->target_name);
    if (out->has_id) {
        copy_text(out->device_id, sizeof(out->device_id), m->target_id);
    }
    finder_camera_pref_sanitize(out);
    return true;
}

bool finder_camera_entry_is_selected_current(const finder_camera_model_t *m,
                                             int entry_pos)
{
    if (m == NULL || entry_pos < 0 || entry_pos >= m->count) {
        return false;
    }
    const finder_camera_entry_t *e = &m->entries[entry_pos];
    if (!e->selected) {
        return false;
    }
    if (m->selected_known && m->selected_name[0] != '\0' &&
        strcmp(e->device_name, m->selected_name) != 0) {
        return false;
    }
    return true;
}

/* ---- mount status classification ----------------------------------------- */

finder_mount_state_t finder_camera_classify_mount(bool response_ok,
                                                  bool selected,
                                                  int connected)
{
    if (!response_ok) {
        return FINDER_MOUNT_UNKNOWN;
    }
    if (!selected) {
        return FINDER_MOUNT_UNAVAILABLE;
    }
    if (connected > 0) {
        return FINDER_MOUNT_CONNECTED;
    }
    if (connected == 0) {
        return FINDER_MOUNT_NOT_CONNECTED;
    }
    return FINDER_MOUNT_UNKNOWN;
}

const char *finder_camera_mount_state_text(finder_mount_state_t state)
{
    switch (state) {
    case FINDER_MOUNT_CHECKING:     return "CHECKING";
    case FINDER_MOUNT_CONNECTED:    return "CONNECTED";
    case FINDER_MOUNT_NOT_CONNECTED:return "NOT CONNECTED";
    case FINDER_MOUNT_UNAVAILABLE:  return "UNAVAILABLE";
    case FINDER_MOUNT_UNKNOWN:
    default:                        return "UNKNOWN";
    }
}

const char *finder_camera_phase_text(finder_camera_phase_t phase)
{
    switch (phase) {
    case FINDER_CAM_PHASE_LIST_LOADING:     return "LIST_LOADING";
    case FINDER_CAM_PHASE_LIST_READY:       return "LIST_READY";
    case FINDER_CAM_PHASE_OPEN_CONFIRM:     return "OPEN_CONFIRM";
    case FINDER_CAM_PHASE_OPEN_PENDING:     return "OPEN_PENDING";
    case FINDER_CAM_PHASE_OPEN_UNCONFIRMED: return "OPEN_UNCONFIRMED";
    case FINDER_CAM_PHASE_CAMERA_SELECTED:  return "CAMERA_SELECTED";
    case FINDER_CAM_PHASE_WAITING_FOR_FRAME:return "WAITING_FOR_FRAME";
    case FINDER_CAM_PHASE_READY:            return "READY";
    case FINDER_CAM_PHASE_ERROR:            return "ERROR";
    case FINDER_CAM_PHASE_NO_CAMERA:
    default:                                return "NO_CAMERA";
    }
}
