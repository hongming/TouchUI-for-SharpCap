/* TouchUI Finder — adaptive camera gain preset builder.
 *
 * Gain is camera/driver dependent and on SharpCap cameras is commonly a
 * dimensionless 0.1 dB value with a model-specific range (for example the
 * ZWO ASI585MC exposes 50..1000).  Build a bounded, sorted list of touch
 * presets from the live readback range: curated useful stops, always
 * including the camera minimum and maximum.
 */
#pragma once

/* Curated gain anchors (0.1 dB style numeric values where applicable).
 * finder_gain_build_presets() filters them to the live camera range and
 * always adds the camera min/max, so cameras such as the ASI585MC (50..1000)
 * expose their full usable range without a fixed 0/100/200/300/400 cap. */
#define MAX_GAIN_PRESETS        15
#define FINDER_GAIN_PRESETS     {0.0f, 100.0f, 200.0f, 300.0f, 400.0f, 500.0f, 600.0f, 700.0f, 800.0f, 900.0f, 1000.0f, 1500.0f, 2000.0f, 3000.0f, 5000.0f}

#ifdef __cplusplus
extern "C" {
#endif

/* Fill out[0..cap-1] with sorted numeric gain presets in [min_v, max_v].
 * Returns the number written (0 for invalid inputs or cap <= 0).  Values
 * closer than 0.5 are deduplicated and the camera maximum is always kept. */
int finder_gain_build_presets(float min_v, float max_v, float *out, int cap);

#ifdef __cplusplus
}
#endif
