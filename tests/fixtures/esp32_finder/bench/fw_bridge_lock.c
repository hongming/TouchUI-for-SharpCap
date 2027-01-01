/* host-only: the Python driver is the only thread; the display lock is a
 * no-op mutex (the real firmware runs update_ui under bsp_display_lock). */
void p15_lock_enter(void) {}
void p15_lock_exit(void) {}
