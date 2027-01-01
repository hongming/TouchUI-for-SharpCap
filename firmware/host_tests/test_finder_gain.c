#include "finder_gain.h"
#include <math.h>
#include <stdio.h>

static int fails = 0;
#define CHECK(x) do { if (!(x)) { printf("FAIL %s:%d %s\n", __FILE__, __LINE__, #x); fails++; } } while (0)

int main(void)
{
    float out[15];
    int n = finder_gain_build_presets(50.0f, 1000.0f, out, 15);
    CHECK(n == 11);
    CHECK(fabsf(out[0] - 50.0f) < 0.01f);
    CHECK(fabsf(out[1] - 100.0f) < 0.01f);
    CHECK(fabsf(out[n - 1] - 1000.0f) < 0.01f);
    for (int i = 1; i < n; i++) CHECK(out[i] > out[i - 1]);

    n = finder_gain_build_presets(0.0f, 400.0f, out, 15);
    CHECK(n == 5);
    CHECK(fabsf(out[0]) < 0.01f && fabsf(out[4] - 400.0f) < 0.01f);

    n = finder_gain_build_presets(0.0f, 600.0f, out, 15);
    CHECK(n == 7 && fabsf(out[0]) < 0.01f && fabsf(out[n - 1] - 600.0f) < 0.01f);

    /* Odd maximum not on an anchor is still always offered. */
    n = finder_gain_build_presets(50.0f, 750.0f, out, 15);
    CHECK(fabsf(out[0] - 50.0f) < 0.01f);
    CHECK(fabsf(out[n - 1] - 750.0f) < 0.01f);

    /* High range stays capped and keeps both bounds. */
    n = finder_gain_build_presets(0.0f, 10000.0f, out, 15);
    CHECK(n == 15);
    CHECK(fabsf(out[0]) < 0.01f && fabsf(out[n - 1] - 10000.0f) < 0.01f);

    /* Degenerate/short ranges and invalid inputs. */
    n = finder_gain_build_presets(300.0f, 300.0f, out, 15);
    CHECK(n == 1 && fabsf(out[0] - 300.0f) < 0.01f);
    CHECK(finder_gain_build_presets(100.0f, 50.0f, out, 15) == 0);
    CHECK(finder_gain_build_presets(NAN, 100.0f, out, 15) == 0);
    CHECK(finder_gain_build_presets(0.0f, 100.0f, NULL, 15) == 0);
    CHECK(finder_gain_build_presets(0.0f, 100.0f, out, 0) == 0);
    CHECK(finder_gain_build_presets(0.0f, 100.0f, out, 2) == 2);

    if (fails) {
        printf("finder_gain: %d failures\n", fails);
        return 1;
    }
    printf("finder_gain: all checks passed\n");
    return 0;
}
