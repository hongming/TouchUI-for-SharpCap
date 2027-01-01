#include "finder_gain.h"

#include <math.h>
#include <stddef.h>

int finder_gain_build_presets(float min_v, float max_v, float *out, int cap)
{
    if (out == NULL || cap <= 0 || !isfinite(min_v) || !isfinite(max_v) ||
        max_v < min_v) {
        return 0;
    }
    if (cap > 32) {
        cap = 32;
    }
    const float anchors[] = FINDER_GAIN_PRESETS;
    const int anchor_n = (int)(sizeof(anchors) / sizeof(anchors[0]));
    float tmp[32];
    int n = 0;
    for (int i = 0; i < anchor_n; i++) {
        if (anchors[i] >= min_v - 0.5f && anchors[i] <= max_v + 0.5f) {
            tmp[n++] = anchors[i];
        }
    }
    /* Always offer the actual camera bounds so unusual ranges are usable. */
    tmp[n++] = min_v;
    if (fabsf(max_v - min_v) > 0.5f) {
        tmp[n++] = max_v;
    }
    /* Insertion sort (n is small and bounded). */
    for (int i = 1; i < n; i++) {
        float key = tmp[i];
        int j = i - 1;
        while (j >= 0 && tmp[j] > key) {
            tmp[j + 1] = tmp[j];
            j--;
        }
        tmp[j + 1] = key;
    }
    int m = 0;
    for (int i = 0; i < n; i++) {
        if (m == 0 || fabsf(tmp[i] - tmp[m - 1]) > 0.5f) {
            tmp[m++] = tmp[i];
        } else if (tmp[i] >= max_v - 0.5f) {
            /* Near-duplicate of an anchor: keep the exact maximum value. */
            tmp[m - 1] = tmp[i];
        }
    }
    while (m > cap) {
        /* Preserve min (first) and max (last); drop nearest interior slot. */
        for (int i = cap - 1; i < m - 1; i++) {
            tmp[i] = tmp[i + 1];
        }
        m--;
    }
    for (int i = 0; i < m; i++) {
        out[i] = tmp[i];
    }
    return m;
}
