/* 15R4A-4 host-only: runs the REAL firmware app_main() until it reaches its
 * idle supervisor loop, then returns to the harness.
 *
 * main.c is compiled with -Dapp_main=p15_fw_app_main; its delay name is
 * renamed with -DvTaskDelay=... only for the glue TU which includes main.c.
 * The supervisor loop calls vTaskDelay(1000 ms); the boot screen delay is
 * 50 ms and the readiness wait 5 ms.  The 1000 ms call is wrapped with a
 * setjmp trampoline (firmware-side, in the glue TU) before entering it. */
#include <setjmp.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
extern jmp_buf p15_app_main_jmp;
extern int p15_app_main_jmp_armed;
extern void p15_fw_app_main(void);
static int g_p15_app_done = 0;
void app_main(void)
{
    if (setjmp(p15_app_main_jmp) == 0) {
        p15_app_main_jmp_armed = 1;
        p15_fw_app_main();
    }
    g_p15_app_done = 1;
}
int p15_app_main_done(void) { return g_p15_app_done; }
