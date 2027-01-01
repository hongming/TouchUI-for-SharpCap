"""Phase 09 Solve Assist firmware/UI/contract static tests.

Compiles/runs the pure-C preferences test and checks the ESP32 Solve Assist
long-press modal, host transaction wiring, restore-unconfirmed priority and
safety boundaries.  Does not require ESP-IDF, hardware, camera or sky.
"""
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIN = ROOT / 'firmware' / 'main'
FW = ROOT / 'firmware'
HOST = ROOT / 'firmware' / 'host_tests'


@unittest.skipUnless((MAIN / 'finder_prefs_core.c').is_file(),
                     'firmware tree not present')
class Phase09PrefsAndContractTests(unittest.TestCase):
    def read(self, relative):
        return (ROOT / relative).read_text(encoding='utf-8')

    def test_prefs_schema9_assist_preset_roundtrip_and_migration(self):
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / 'test_finder_prefs_core'
            subprocess.run(
                ['cc', '-std=c11', '-Wall', '-Wextra', '-Werror',
                 '-I', str(MAIN), str(HOST / 'test_finder_prefs_core.c'),
                 str(MAIN / 'finder_prefs_core.c'), '-o', str(exe)],
                check=True)
            result = subprocess.run([str(exe)], check=True,
                                    capture_output=True, text=True)
            self.assertIn('finder_prefs_core: all checks passed',
                          result.stdout)
        prefs_h = self.read('firmware/main/finder_prefs_core.h')
        prefs_c = self.read('firmware/main/finder_prefs_core.c')
        for line in ('#define FINDER_PREFS_SCHEMA_VERSION 9u',
                     '#define FINDER_PREFS_BLOB_SIZE      20u',
                     '#define FINDER_PREFS_ASSIST_PRESET_0_5S 0u',
                     '#define FINDER_PREFS_ASSIST_PRESET_5S   4u',
                     '#define FINDER_PREFS_DEFAULT_ASSIST_PRESET FINDER_PREFS_ASSIST_PRESET_2S'):
            self.assertIn(line, prefs_h)
        self.assertIn('solve_assist_preset', prefs_h)
        self.assertIn('uint16_t finder_prefs_assist_exposure_ms', prefs_h)
        self.assertIn('p->solve_assist_preset = FINDER_PREFS_DEFAULT_ASSIST_PRESET',
                      prefs_c)
        self.assertIn('out[5] = v.solve_assist_preset', prefs_c)
        self.assertIn("'solve.assist.start'", self.read('bridge/control_api.py'))
        self.assertIn("'solve.assist.status'", self.read('bridge/control_api.py'))
        self.assertIn("'solve.assist.cancel'", self.read('bridge/control_api.py'))
        usb = self.read('bridge/usb_link.py')
        for cmd in ('solve.assist.start', 'solve.assist.status',
                    'solve.assist.cancel'):
            self.assertIn(cmd, usb)
        manifest = self.read('packaging/package-files.txt')
        for entry in ('bridge/solve_assist.py => bridge/solve_assist.py',
                      'tests/test_solve_assist.py => tests/test_solve_assist.py',
                      'tests/test_finder_ui_phase09.py => tests/test_finder_ui_phase09.py'):
            self.assertIn(entry, manifest)


@unittest.skipUnless((MAIN / 'main.c').is_file(), 'firmware tree not present')
class FinderUiPhase09StaticTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding='utf-8')

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    def test_long_press_solve_opens_assist_without_ordinary_solve(self):
        cfg = self.read('finder_config.h')
        self.assertIn('#define FINDER_ASSIST_LONG_PRESS_MS   800', cfg)
        main_c = self.read('main.c')
        cb = self.section(main_c, 'static void solve_click_cb',
                          'static void overlay_click_cb')
        self.assertIn('LV_EVENT_PRESSED', cb)
        self.assertIn('LV_EVENT_LONG_PRESSED', cb)
        self.assertIn('LV_EVENT_CLICKED', cb)
        self.assertIn('g_solve_long_fired = true', cb)
        self.assertIn('solve_assist_open();', cb)
        self.assertIn('if (g_solve_long_fired)', cb)
        self.assertIn('send_ui_cmd(CMD_SOLVE, 0);', cb)
        build = self.section(main_c, 'static void build_ui',
                             'static void update_ui')
        self.assertIn('build_solve_assist_modal(scr);', build)
        self.assertIn('lv_indev_set_long_press_time(indev, FINDER_ASSIST_LONG_PRESS_MS)',
                      build)
        self.assertIn('lv_obj_add_event_cb(g_solve_btn, solve_click_cb, LV_EVENT_LONG_PRESSED, NULL)',
                      build)
        # No permanent fourth Dock button; Solve button is reused.
        self.assertNotIn('"Assist"', build)
        self.assertNotIn('"Solve Assist"', build)
        self.assertEqual(build.count('make_button(g_dock, "Solve"'), 1)

    def test_compact_panel_presets_filtering_and_preference(self):
        main_c = self.read('main.c')
        modal = self.section(main_c, 'static void build_solve_assist_modal',
                             'static void target_lock_chip_cb')
        for text in ('"SOLVE ASSIST"', '"Current exposure   --"',
                     '"Gain unchanged"', '"START"', '"Close"'):
            self.assertIn(text, modal)
        for label in ('"0.5s"', '"1s"', '"2s"', '"3s"', '"5s"'):
            self.assertIn(label, main_c)
        refresh = self.section(main_c, 'static void refresh_solve_assist_modal_ui',
                               'static void build_solve_assist_modal')
        self.assertIn('assist_presets_seen', refresh)
        self.assertIn('assist_presets_mask', refresh)
        self.assertIn('set_obj_shown(btn, avail)', refresh)
        self.assertIn('set_button_enabled(btn, !active && avail)', refresh)
        self.assertIn('High priority: exposure restore unconfirmed', refresh)
        self.assertIn('Current exposure   %u ms', refresh)
        self.assertIn('g_assist_selected_idx', refresh)
        # Remembered preference is updated in worker only after real success;
        # UI callbacks never flush NVS directly.
        worker = self.section(main_c, 'static void solve_assist_apply_result',
                              'static bool poll_solve_assist_once')
        self.assertIn('pref.solve_assist_preset = (uint8_t)idx', worker)
        self.assertIn('finder_prefs_update(&pref)', worker)
        self.assertIn('if (solve_success && preset_ms >= 0)', worker)
        for forbidden in ('finder_prefs_flush', 'nvs_'):
            self.assertNotIn(forbidden, modal)
            self.assertNotIn(forbidden, refresh)

    def test_worker_transaction_polling_reconnect_and_commands(self):
        main_c = self.read('main.c')
        self.assertIn('CMD_SOLVE_ASSIST_OPEN', main_c)
        self.assertIn('CMD_SOLVE_ASSIST_START', main_c)
        self.assertIn('CMD_SOLVE_ASSIST_CANCEL', main_c)
        self.assertIn('solve.assist.start', main_c)
        self.assertIn('solve.assist.status', main_c)
        self.assertIn('solve.assist.cancel', main_c)
        cfg = self.read('finder_config.h')
        self.assertIn('#define FINDER_ASSIST_POLL_MS         300', cfg)
        loop = self.section(main_c, 'static void cmd_task',
                            '/* ---------- worker: preview')
        self.assertIn('FINDER_ASSIST_POLL_MS', loop)
        self.assertIn('s_assist_poll_now = true;   /* adopt/query transaction after reconnect */',
                      loop)
        self.assertIn('if (!assist_active && solving', loop)
        self.assertIn('} else if (!assist_active && !solving) {', loop)
        self.assertIn('if (!assist_active) {', loop)
        self.assertIn('target_lock_force_recheck();', loop)
        self.assertIn('solve_assist_send_start(cmd->index)', main_c)
        self.assertIn('solve_assist_send_cancel();', main_c)
        self.assertIn('if (assist_busy)', main_c)
        # Device asks the host for status; it does not execute camera.set
        # sequences itself for Solve Assist.
        assist_block = main_c[main_c.index('/* ---------- Phase 09: Solve Assist worker'):
                              main_c.index('static void parse_geometry_fields')]
        self.assertNotIn('camera.set', assist_block)
        self.assertNotIn('"Exposure"', assist_block)
        self.assertNotIn('mount.', assist_block)

    def test_restore_unconfirmed_priority_and_feedback_texts(self):
        main_c = self.read('main.c')
        setter = self.section(main_c, 'static void state_set_message',
                              'static void assist_set_priority_message')
        self.assertIn('if (s_assist_message_priority)', setter)
        self.assertIn('return;', setter)
        priority = self.section(main_c, 'static void assist_set_priority_message',
                                '/* Clear only the untrusted position/offset')
        self.assertIn('s_assist_message_priority = true', priority)
        worker = self.section(main_c, 'static void solve_assist_apply_result',
                              'static bool poll_solve_assist_once')
        self.assertIn('Exposure unconfirmed', worker)
        self.assertIn('assist_set_priority_message("Exposure unconfirmed")', worker)
        self.assertIn('s_state.assist_restore_unconfirmed = restore_unconfirmed',
                      worker)
        self.assertIn('if (terminal)', worker)
        self.assertIn('apply_validity_json(validity, false)', worker)
        self.assertIn('if (restore_unconfirmed)', worker)
        self.assertIn('state_set_message(outcome)', worker)
        # Phase 06 calibration point / Phase 08 lock identity are preserved:
        # position is cleared on invalidation, identity is never cleared, and
        # the resolve service re-runs after a terminal assist result.
        self.assertIn('lock_clear_position_locked(&s_state.lock)', worker)
        for forbidden in ('lock_clear_identity', 'target_lock_clear', 'lock.active = false',
                          'optics.calibration', 'optics.profile.select',
                          'reticle_mode ='):
            self.assertNotIn(forbidden, worker)
        self.assertIn('target_lock_force_recheck();', worker)
        # Modal status and sleep behavior.
        upd = self.section(main_c, 'static void update_ui', 'static void usb_device_init')
        self.assertIn('refresh_solve_assist_modal_ui()', upd)
        self.assertIn('refresh_angular_scale();', main_c)
        self.assertIn('!snap.assist_active && prefs.screen_timeout_s > 0', upd)
        modal = self.section(main_c, 'static bool modal_any_open',
                             'static const uint16_t k_autooff_values')
        self.assertIn('solve_assist_modal_visible()', modal)

    def test_no_forbidden_device_control_or_new_task_timer(self):
        main_c = self.read('main.c')
        assist_ui = main_c[main_c.index('/* ---------- Phase 09: Solve Assist modal'):
                           main_c.index('static void target_lock_chip_cb')]
        worker = main_c[main_c.index('/* ---------- Phase 09: Solve Assist worker'):
                        main_c.index('static void parse_geometry_fields')]
        for code in (assist_ui, worker):
            for forbidden in ('mount.goto', 'mount.stop', 'mount.sync',
                              'mount.tracking.set', 'mount.jog', 'unpark',
                              'camera.select', 'camera.capture', 'camera.recording',
                              'focuser.move', 'TargetName', 'camera.set'):
                self.assertNotIn(forbidden, code)
        # No new FreeRTOS task/timer or PSRAM allocation in Phase 09 blocks.
        for code in (assist_ui, worker):
            for forbidden in ('xTaskCreate', 'lv_timer_create', 'heap_caps_malloc',
                              'heap_caps_calloc', 'malloc(', 'calloc('):
                self.assertNotIn(forbidden, code)


if __name__ == '__main__':
    unittest.main()
