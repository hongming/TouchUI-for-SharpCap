/* Phase 14R5: preview source identity vs JPEG payload vs rendered frame. */
#include "finder_diag.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

static int failures = 0;
#define CHECK(cond) do { \
    if (!(cond)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); failures++; } \
} while (0)

int main(void)
{
    finder_preview_health_t pv;
    finder_preview_metrics_t m;
    finder_pv_init(&pv);
    finder_pv_note_session_start(&pv, 1000, false);

    /* Full frame for source-1: JPEG + rendered + one source identity. */
    finder_pv_note_update(&pv, 1100, "src-1", 50.0f, "live", true, true);
    finder_pv_compute(&pv, 1150, true, false, &m);
    CHECK(pv.have_jpeg && pv.jpeg_frames == 1);
    CHECK(pv.rendered_frames == 1);
    CHECK(pv.meta_only_frames == 0);
    CHECK(pv.source_changes == 1);
    CHECK(m.have_jpeg && m.jpeg_frames == 1 && m.rendered_frames == 1);
    CHECK(pv.last_jpeg_ms == 1100 && pv.last_render_ms == 1100);
    CHECK(pv.last_new_source_ms == 1100);

    /* Same source identity + meta-only repeat: delivered metadata advances
     * update time, but neither JPEG received nor rendered nor new source. */
    finder_pv_note_update(&pv, 1600, "src-1", 50.0f, "live", false, false);
    finder_pv_compute(&pv, 1650, true, false, &m);
    CHECK(pv.have_jpeg && pv.jpeg_frames == 1);
    CHECK(pv.rendered_frames == 1);
    CHECK(pv.meta_only_frames == 1);
    CHECK(pv.source_changes == 1);
    CHECK(pv.last_jpeg_ms == 1100);
    CHECK(pv.last_render_ms == 1100);
    CHECK(pv.last_new_source_ms == 1100);
    CHECK(pv.last_update_ms == 1600);

    /* Static content but advancing source identity (meta-only repeat): source
     * identity and last-new-source advance without claiming JPEG/render. */
    finder_pv_note_update(&pv, 2100, "src-2", 50.0f, NULL, false, false);
    CHECK(pv.jpeg_frames == 1);
    CHECK(pv.rendered_frames == 1);
    CHECK(pv.meta_only_frames == 2);
    CHECK(pv.source_changes == 2);
    CHECK(pv.last_jpeg_ms == 1100);
    CHECK(pv.last_new_source_ms == 2100);

    /* Next full frame with a new identity renders and counts JPEG again. */
    finder_pv_note_update(&pv, 2600, "src-3", 50.0f, NULL, true, true);
    CHECK(pv.jpeg_frames == 2);
    CHECK(pv.rendered_frames == 2);
    CHECK(pv.source_changes == 3);
    CHECK(pv.last_jpeg_ms == 2600);
    CHECK(pv.last_render_ms == 2600);

    /* Session start clears per-session frame counters/identity. */
    finder_pv_note_session_start(&pv, 3000, true);
    CHECK(!pv.have_jpeg && pv.jpeg_frames == 0 && pv.rendered_frames == 0);
    CHECK(pv.meta_only_frames == 0 && pv.source_changes == 0);

    if (failures == 0) {
        printf("finder_preview_identity: all checks passed\n");
        return 0;
    }
    printf("finder_preview_identity: %d failure(s)\n", failures);
    return 1;
}
