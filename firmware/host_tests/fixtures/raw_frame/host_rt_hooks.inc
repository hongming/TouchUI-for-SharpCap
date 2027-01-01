/* Host-only hooks for the 15R4A-0 raw-frame harness (not product code). */
/* 15R4B: including this header into a host harness TU IS what enables the
 * product's HOST_RT_HOOKS observation section and the H_TAKE/H_GIVE/H_DELAY
 * wrappers (a firmware build never includes it and never defines the
 * macro). */
#ifndef HOST_RT_HOOKS
#define HOST_RT_HOOKS 1
#endif
#ifdef HOST_RT_HOOKS
/* 15R4B-7: 15R4A-3 observation event, called from the HOST_RT_HOOKS-only
 * host_tx_settle_observe() in usb_link.c; declared here so the host harness
 * compiles without a K&R implicit declaration (gcc 13: -w hides the warning
 * on Apple clang only).  Defined in usb_rt_tu.c / the r0 stub harness. */
extern void host_chain_add_ev(int kind, int a, int b);
extern void host_tx_frame_hook(void);
extern void host_rx_frame_hook(const uint8_t *payload, size_t len);
extern void host_echo_shadow_add(const void *payload, size_t len);
extern int host_frame_size_snapshot(void);
/* Host scheduler coordination (implemented in usb_rt_tu.c). */
extern bool s_host_blocking_enabled;
extern void host_task_enter(void);
extern void host_task_rx_wait(void);
extern BaseType_t host_take(SemaphoreHandle_t s, TickType_t wait);
extern BaseType_t host_give(SemaphoreHandle_t s);
extern void host_delay(TickType_t ticks);
#define H_TAKE(s, w) xSemaphoreTake((s), (w))
#define H_GIVE(s) xSemaphoreGive((s))
#define H_DELAY(t) vTaskDelay((t))
#endif
