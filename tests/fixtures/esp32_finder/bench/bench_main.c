/* 15R4A-4 bench binary main: a passive worker for the Python ctypes driver
 * (stdin/stdout framing; see tests/test_finder_ui_phase15r4a4.py). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <pthread.h>
#include "bench_api.h"
static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;
void p15_lock_enter(void) { pthread_mutex_lock(&g_mu); }
void p15_lock_exit(void) { pthread_mutex_unlock(&g_mu); }
int main(int argc, char **argv)
{
    (void)argc; (void)argv;
    p15_lvgl_init();
    return 0;
}
