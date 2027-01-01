/* 15R4B-3/15R4B-7 host-only measurement clock for the offline STOP UI
 * feedback probe (test fixture, never product code).
 *
 * One stamp source shared by BOTH sides of every probe measurement:
 *   - the press stamp of the Python driver (test_finder_ui_phase15r4a3._sp
 *     loads p15_host_clock_now_ns from the bench library before it is first
 *     used), and
 *   - the C render probe in the real stop_ui_refresh() path (bench_glue.c).
 * Because the two stamps come from the same function of the same binary,
 * (probe - press) is >= 0 on every host by construction: they can never be
 * read from two clocks that advance at different paces (two system clocks
 * can, e.g. on a NTP step, an emulated counter, or a namespace libc).
 *
 * The value: Windows performance counter (QueryPerformanceCounter, ns),
 * macOS and Linux CLOCK_MONOTONIC in ns, other POSIX gettimeofday (us * 1e3)
 * with clock_gettime when available.  Relative values only; a monotonic
 * nanosecond count, not an absolute time. */
#ifndef P15_HOST_CLOCK_H
#define P15_HOST_CLOCK_H
#include <stdint.h>

#if defined(_WIN32)
#include <windows.h>
static int64_t p15_host_clock_now_ns(void)
{
    static LARGE_INTEGER freq;
    LARGE_INTEGER now;
    long long f, c;
    if (freq.QuadPart == 0) {
        freq.QuadPart = 1;
        QueryPerformanceFrequency(&freq);
    }
    QueryPerformanceCounter(&now);
    f = freq.QuadPart > 0 ? freq.QuadPart : 1;
    c = now.QuadPart;
    return (int64_t)((c / f) * 1000000000LL + ((c % f) * 1000000000LL) / f);
}
#elif defined(CLOCK_MONOTONIC)
#include <time.h>
static int64_t p15_host_clock_now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + (int64_t)ts.tv_nsec;
}
#else
#include <sys/time.h>
static int64_t p15_host_clock_now_ns(void)
{
    struct timeval tv;
    gettimeofday(&tv, NULL);
    return (int64_t)tv.tv_sec * 1000000000LL + (int64_t)tv.tv_usec * 1000LL;
}
#endif
#endif
