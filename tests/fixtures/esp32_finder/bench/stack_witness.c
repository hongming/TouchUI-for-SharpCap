/* 15R4B-3 host-only stack witness for the offline-LVGL STOP UI feedback
 * probe (test fixture, never product code).  Same formula as
 * bench_glue.c p15_bench_stop_now_ns on macOS: stack top of the calling
 * thread (pthread_get_stackaddr_np; fixed per process, ASLR per host boot)
 * plus the distance from the current stack pointer to that top.  The
 * stack only grows down, so the value is non-decreasing within a process
 * and (probe - press) >= 0 without wrap arithmetic for a probe call made
 * while the press frame is live.  Relative values only, not a clock. */
#include <stdint.h>
#include <pthread.h>
int64_t p15_bench_stack_witness_ns(void)
{
    uintptr_t sp = (uintptr_t)&sp;
    uintptr_t top = (uintptr_t)pthread_get_stackaddr_np(pthread_self());
    return (int64_t)(top + (top - sp));
}
