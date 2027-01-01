"""V0.4 Phase 12B — camera selection & SharpCap hardware startup linkage.

Covers the pure-C camera list/preference/state module, USB allowlist and
backend safety contracts, firmware static integration and the preview
ownership / camera identity contracts.  Simulated/static only: no real
SharpCap, camera, mount or ESP32 hardware is used.
"""
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIN = ROOT / 'firmware' / 'main'
HOST = ROOT / 'firmware' / 'host_tests'


class Phase12bCameraModelTests(unittest.TestCase):
    def test_host_camera_model_compiles_and_passes(self):
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / 'test_finder_camera'
            subprocess.run(
                ['cc', '-std=c11', '-Wall', '-Wextra', '-Werror',
                 '-I', str(MAIN), str(HOST / 'test_finder_camera.c'),
                 str(MAIN / 'finder_camera.c'), '-o', str(exe)],
                check=True)
            result = subprocess.run([str(exe)], check=True,
                                    capture_output=True, text=True)
            self.assertIn('finder_camera host tests OK', result.stdout)

    def test_host_camera_test_covers_required_list_and_identity_cases(self):
        text = (HOST / 'test_finder_camera.c').read_text(encoding='utf-8')
        for marker in (
                'SharpCap Test Camera', 'ZWO ASI585MC', 'Very Long Camera Name',
                'Long name is preserved and selectable', 'dup',
                'Same-name replacement with a different stable id',
                'A changed list arrives before confirm', 'stale seq ignored',
                'A later list refresh', 'last-used', 'Absent last-used',
                'Name-only preference with duplicate names is ambiguous',
                'finder_camera_prepare_retry',
                'finder_camera_target_identity_matches',
                'finder_camera_classify_mount', 'NOT CONNECTED',
                'UNAVAILABLE', 'UNKNOWN', 'CHECKING'):
            self.assertIn(marker, text)


@unittest.skipUnless((MAIN / 'main.c').is_file(), 'firmware tree not present')
class Phase12bFirmwareStaticTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding='utf-8')

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    # ---- A: USB permissions / limits -------------------------------------
    def test_a_usb_only_authorized_camera_commands_and_limits(self):
        from bridge import usb_link
        from bridge.control_api import CONTROL_ALLOWED_COMMANDS
        for cmd in ('camera.list', 'camera.select'):
            self.assertIn(cmd, usb_link.DEVICE_ALLOWED_COMMANDS)
            self.assertIn(cmd, CONTROL_ALLOWED_COMMANDS)
        for forbidden in ('mount.goto', 'mount.connect', 'mount.disconnect',
                          'mount.sync', 'mount.jog.start', 'mount.tracking.set',
                          'focuser.connect', 'focuser.disconnect', 'focuser.move',
                          'camera.capture.still', 'camera.recording.start',
                          'annotation.overlay'):
            self.assertNotIn(forbidden, usb_link.DEVICE_ALLOWED_COMMANDS)
        forwarder = usb_link.GatewayForwarder('test-token')
        for cmd in ('camera.list', 'camera.select'):
            body = ('{"command":"%s","params":{"index":0,"device_name":"Cam"}}'
                    % cmd).encode()
            self.assertIsNone(forwarder.check_request('POST', '/api/command', body))
        for forbidden in ('mount.connect', 'mount.disconnect', 'focuser.connect',
                          'camera.capture.still'):
            body = ('{"command":"%s","params":{}}' % forbidden).encode()
            self.assertIsNotNone(forwarder.check_request('POST', '/api/command', body))
        self.assertGreaterEqual(usb_link.CAMERA_SELECT_RELAY_TIMEOUT, 45.0)
        self.assertEqual(forwarder._forward_timeout('camera.select'),
                         usb_link.CAMERA_SELECT_RELAY_TIMEOUT)
        # Unknown/extra params are validated by the backend adapter, not the
        # relay; the adapter rejects invalid index/name/device_id shapes.
        adapter = (ROOT / 'bridge' / 'sharpcap_control.py').read_text(encoding='utf-8')
        select = self.section(adapter, '    def camera_select(self, params):',
                              '    def _same_camera_native')
        for marker in ("set(params) not in ({'index', 'device_name'}",
                       "{'index', 'device_name', 'device_id'}",
                       "BridgeError('invalid_params'",
                       "BridgeError('camera_list_changed'",
                       "device_id must be a non-empty", 'camera_list_changed'):
            self.assertIn(marker, select)
        self.assertIn('device_id', adapter)
        self.assertNotIn('VideoDeviceId', select)   # only opaque derived id returned

    def test_a_firmware_request_envelope_fits_long_camera_names(self):
        cfg = self.read('finder_config.h')
        self.assertIn('#define CAMERA_SELECT_TIMEOUT_MS 52000', cfg)
        self.assertIn('#define CAMERA_LIST_TIMEOUT_MS   8000', cfg)
        main_c = self.read('main.c')
        self.assertIn('char request[1280];', main_c)
        usb = self.read('usb_link.c')
        self.assertIn('request_cap = 1536', usb)
        self.assertIn('cJSON_PrintUnformatted(params)', main_c)

    # ---- B: camera list / no-camera UI -----------------------------------
    def test_b_camera_list_parsing_and_no_camera_ui(self):
        main_c = self.read('main.c')
        begin = self.section(main_c, 'static void camera_begin_list_request',
                             'static bool preview_stop_owned_session')
        for marker in ('gateway_command("camera.list"', '"cameras"',
                       '"available"', '"device_name"', '"device_id"',
                       '"selected"', 'finder_camera_list_apply',
                       'FINDER_CAMERA_MAX'):
            self.assertIn(marker, begin)
        self.assertIn('camera_begin_list_request();', main_c)
        self.assertIn('finder_camera_last_used_entry', main_c)
        # Adapter diagnostics first: overlay only when host/adapter are ready.
        show = self.section(main_c, 'static bool camera_showable_host',
                            'static const char *camera_phase_status_text')
        self.assertIn('FINDER_DIAG_LAYER_GATEWAY', show)
        self.assertIn('FINDER_DIAG_LAYER_ADAPTER', show)
        self.assertIn('FINDER_DIAG_ST_READY', show)
        self.assertIn('rep->host_fresh', show)
        ui = self.section(main_c, 'static void build_camera_ui',
                          'static bool camera_showable_host')
        for text in ('"SELECT CAMERA"', '"REFRESH"', '"Prev"', '"Next"',
                     '"Camera..."', '"System Status..."', '"Change Camera..."',
                     '"Refresh List"', '"STARTING HARDWARE"', '"Open camera?"',
                     '"Camera"', '"Mount"', '"Preview"'):
            self.assertIn(text, main_c)
        # No permanent Dock button; camera panel is built once, refresh never
        # rebuilds the whole UI (only cached label/visibility updates).
        build = self.section(main_c, 'static void build_ui',
                             'static const char *solution_state_name')
        self.assertEqual(build.count('make_button(g_dock, '), 3)
        self.assertEqual(build.count('build_camera_ui(scr);'), 1)
        refresh = self.section(
            main_c,
            'static void refresh_camera_ui(const app_state_t *snap, bool paired,\n'
            '                              const finder_diag_report_t *rep)\n{',
            '/* ---------- Phase 08: target lock UI')
        for forbidden in ('lv_obj_create(', 'make_button(', 'make_label(',
                          'build_camera_ui('):
            self.assertNotIn(forbidden, refresh)
        self.assertIn('ui_set_label_cached', refresh)
        self.assertIn('lv_obj_add_flag', refresh)
        # Rows preserve last-used first ordering while still mapping back to
        # SharpCap's original entry/index via display_entry.
        self.assertIn('finder_camera_display_entry', main_c)
        self.assertIn('"Last used"', main_c)
        self.assertNotIn('"Last used"', build)
        # Rows on later pages must carry the global display position, not the
        # page-local row slot; callbacks resolve that global position through
        # finder_camera_display_entry().  (14R6-C real-board finding: storing
        # the slot selected page-1 cameras from every page.)
        rows = self.section(main_c, 'static void camera_update_rows',
                            'static void camera_page_prev_next')
        self.assertIn('int display_pos = s_camera_page * FINDER_CAMERA_PAGE_SIZE + i;',
                      rows)
        self.assertIn('lv_obj_set_user_data(rows[i], (void *)(intptr_t)display_pos);',
                      rows)
        self.assertNotIn('lv_obj_set_user_data(rows[i], (void *)(intptr_t)i);', rows)

    def test_b_suppress_incompatible_controls_without_camera(self):
        main_c = self.read('main.c')
        upd = self.section(main_c, 'static void update_ui', 'static void usb_device_init')
        self.assertIn('refresh_camera_ui(&snap', upd)
        self.assertIn('bool cam_ready = camera_controls_ready();', upd)
        self.assertIn('gate_btns[4] = {g_exp_btn, g_gain_btn, g_solve_btn, g_overlay_btn}', upd)
        self.assertIn('lv_obj_add_state(gate_btns[gi], LV_STATE_DISABLED)', upd)
        self.assertIn('!cam_ready ? "Solve"', upd)
        self.assertIn('camera_controls_ready()', main_c)
        # Settings/brightness/night theme remain reachable; camera overlay does
        # not block preview gestures from falling through to the hidden image.
        self.assertIn('s_camera_overlay_visible', main_c)
        self.assertIn('if (g_modal_open)', main_c)
        self.assertIn('if (s_camera_overlay_visible || s_startup_ui_visible)', main_c)

    # ---- C: camera startup flow / timeout safety -------------------------
    def test_c_explicit_confirm_only_and_no_automatic_select(self):
        main_c = self.read('main.c')
        # Only explicit UI confirmation/retry commands can reach the single
        # camera.select call site inside camera_perform_open().
        self.assertEqual(main_c.count('gateway_command("camera.select"'), 1)
        perform = self.section(main_c, 'static void camera_perform_open',
                               'static void camera_abort_attempt')
        self.assertIn('gateway_command("camera.select"', perform)
        self.assertIn('camera_preview_hold_begin()', perform)
        self.assertIn('CAMERA_SELECT_TIMEOUT_MS', perform)
        self.assertIn('CAMERA_READY_TIMEOUT_MS', perform)
        self.assertIn('CAMERA_READY_POLL_MS', perform)
        self.assertIn('finder_camera_note_selected', perform)
        self.assertIn('finder_camera_note_unconfirmed', perform)
        self.assertIn('finder_camera_target_identity_matches', perform)
        self.assertIn('camera_finalize_target_confirmed', perform)
        self.assertIn('camera_finalize_external_actual', perform)
        # No automatic calls from boot, polling, link recovery or list refresh.
        app = self.section(main_c, 'void app_main(void)', 'while (true)')
        self.assertNotIn('camera_perform_open', app)
        self.assertNotIn('camera.select', app)
        begin = self.section(main_c, 'static void camera_begin_list_request',
                             'static bool preview_stop_owned_session')
        self.assertNotIn('camera.select', begin)
        self.assertNotIn('camera_perform_open', begin)
        handler = self.section(main_c, 'static void handle_command',
                               'static void cmd_task')
        self.assertIn('case CMD_CAMERA_CONFIRM', handler)
        self.assertIn('finder_camera_confirm_open', handler)
        self.assertIn('case CMD_CAMERA_RETRY', handler)
        self.assertNotIn('camera.select', handler.replace(
            'camera_begin_list_request();', ''))
        # Rapid repeat taps: modal hidden immediately on confirm and phase
        # OPEN_PENDING/row disabled prevents a second queue while in flight.
        ui = self.section(main_c, 'static void cam_confirm_open_cb',
                          'static void camera_page_open_cb')
        self.assertIn('FINDER_CAM_PHASE_OPEN_CONFIRM', ui)
        self.assertIn('send_ui_cmd(CMD_CAMERA_CONFIRM, 0);', ui)
        self.assertEqual(main_c.count('send_ui_cmd(CMD_CAMERA_CONFIRM, 0);'), 1)
        self.assertEqual(main_c.count('send_ui_cmd(CMD_CAMERA_RETRY, 0);'), 1)

    def test_c_timeout_never_resends_and_reconciliation_is_bounded(self):
        main_c = self.read('main.c')
        perform = self.section(main_c, 'static void camera_perform_open',
                               'static void camera_abort_attempt')
        # Timeout keeps requested identity, leaves preview held, never loops
        # back into camera.select; reconciliation uses read-only camera.get.
        self.assertIn('resp.status == 0 || resp.status == 408', perform)
        self.assertIn('finder_camera_note_unconfirmed', perform)
        self.assertIn('s_camera_reconcile_attempts = 0;', perform)
        reconcile = self.section(main_c, 'static void camera_reconcile_unconfirmed_once',
                                 'static void camera_perform_open')
        self.assertIn('refresh_camera();', reconcile)
        self.assertNotIn('camera.select', reconcile)
        self.assertIn('finder_camera_target_identity_matches', reconcile)
        self.assertIn('camera_finalize_external_actual', reconcile)
        cmd = self.section(main_c, 'static void cmd_task',
                           'static uint8_t *decode_jpeg')
        self.assertIn('CAMERA_RECONCILE_MAX', cmd)
        self.assertIn('CAMERA_RECONCILE_MS', cmd)
        self.assertIn('camera_reconcile_unconfirmed_once();', cmd)
        self.assertIn('Camera state unconfirmed; tap Retry or Cancel', cmd)
        cfg = self.read('finder_config.h')
        self.assertIn('#define CAMERA_RECONCILE_MAX     3', cfg)
        self.assertIn('#define CAMERA_RECONCILE_MS      1500', cfg)
        self.assertIn('#define CAMERA_FRAME_WAIT_MS     15000', cfg)
        self.assertIn('#define CAMERA_PREVIEW_HOLD_WAIT_MS 9000', cfg)
        # No timeout auto-resend anywhere; retry re-verifies camera.get first.
        retry = self.section(main_c, 'static void camera_retry_open',
                             '/* ---------- worker: solve + overlay ---------- */')
        self.assertIn('refresh_camera()', retry)
        self.assertIn('camera_finalize_target_confirmed', retry)
        self.assertIn('finder_camera_prepare_retry', retry)
        self.assertEqual(retry.count('camera_perform_open'), 1)
        # Usb reconnect/link loss clears evidence and resets reconcile budget.
        self.assertIn('s_camera_reconcile_attempts = 0;', cmd)
        self.assertIn('s_state.mount_state = FINDER_MOUNT_UNKNOWN;', cmd)
        self.assertIn('finder_camera_target_identity_matches', main_c)

    def test_c_camera_usable_but_first_frame_missing_is_not_ready(self):
        main_c = self.read('main.c')
        wait = self.section(main_c, 'static void camera_wait_first_frame_and_mark_ready',
                            'static void camera_finalize_target_confirmed')
        self.assertIn('CAMERA_FRAME_WAIT_MS', wait)
        self.assertIn('s_preview_frame_seq', wait)
        self.assertIn('finder_camera_note_ready', wait)
        self.assertIn('finder_camera_note_waiting_frame', wait)
        self.assertIn('Camera opened; waiting for preview frame', wait)
        self.assertIn('"Retry preview"', main_c)
        self.assertIn('s_preview_retry_gen++;', main_c)

    # ---- D: switching / preview ownership / failure recovery -------------
    def test_d_preview_ownership_and_switch_sequence(self):
        main_c = self.read('main.c')
        cfg = self.read('finder_config.h')
        self.assertIn('#define FINDER_PREVIEW_OWNER     "touchui-finder"', cfg)
        preview = self.section(main_c, 'static void preview_task',
                               '/* ---------- UI ---------- */')
        self.assertIn('"owner\\":\\"" FINDER_PREVIEW_OWNER', preview)
        self.assertIn('cJSON_GetObjectItem(result, "owned")', preview)
        self.assertIn('preview_stop_owned_session', preview)
        self.assertIn('s_preview_foreign_active', preview)
        # Hold stops own session and acknowledges only after confirmed stop;
        # foreign session is reported and never stopped.
        self.assertIn('g_preview_hold_ack = true;', preview)
        self.assertIn('g_preview_hold_foreign = s_preview_foreign_active;', preview)
        self.assertIn('if (g_preview_hold) {\n            continue;\n        }', preview)
        self.assertIn('if (!g_screen_on || g_preview_hold)', preview)
        self.assertNotIn('live_preview.stop_all', main_c)
        # The hold check occurs before the session-start block so a just
        # stopped old session cannot be rebuilt during a camera switch.
        self.assertLess(preview.index('if (g_preview_hold) {'),
                        preview.index('if (session[0] == \'\\0\') {'))
        owned = self.section(main_c, 'static bool preview_stop_owned_session',
                             'static bool camera_preview_hold_begin')
        self.assertIn('FINDER_PREVIEW_OWNER', owned)
        self.assertIn('"live_preview.stop"', owned)
        self.assertIn('not_owner', main_c)  # backend error preserved, not forced
        # Backend preview ownership remains enforced and never lets one client
        # stop another client's session.
        cp = (ROOT / 'bridge' / 'control_preview.py').read_text(encoding='utf-8')
        self.assertIn("raise BridgeError('not_owner'", cp)
        self.assertIn("'owned'", cp)
        self.assertIn("if session.get('owner') != owner:", cp)

    def test_d_switch_failure_restores_old_preview_and_backend_checks_kept(self):
        main_c = self.read('main.c')
        perform = self.section(main_c, 'static void camera_perform_open',
                               'static void camera_abort_attempt')
        fail_block = perform[perform.index('Definitive refusal'):
                             perform.index('finder_camera_note_selected')]
        self.assertIn('g_preview_hold = false;', fail_block)
        self.assertIn('refresh_camera();', fail_block)
        self.assertIn('state_set_message(err);', fail_block)
        self.assertNotIn('finder_camera_note_ready', fail_block)
        self.assertIn('Preview is in use by another client; camera switch refused',
                      perform)
        self.assertIn('Preview owned by another client; switch refused', perform)
        abort = self.section(main_c, 'static void camera_abort_attempt',
                             'static void camera_retry_open')
        self.assertIn('g_preview_hold = false;', abort)
        self.assertIn('refresh_camera();', abort)
        self.assertNotIn('camera.select', abort)
        # Backend camera.select safety checks were not weakened.
        adapter = (ROOT / 'bridge' / 'sharpcap_control.py').read_text(encoding='utf-8')
        select = self.section(adapter, '    def camera_select(self, params):',
                              '    def _same_camera_native')
        for marker in ("self.solves.lock.acquire(False)", "solves.is_active()",
                       "control_preview.session_active()", "Capturing",
                       "CapturingSingleFrame", "DeepSkyAnnotation", "IsActive",
                       "self.mount.has_active_jog()", "self.mount.has_active_task()",
                       "camera_list_changed", "invalid_params"):
            self.assertIn(marker, select)
        # The switch warning text is present in the UI.
        self.assertIn('Changing camera interrupts live preview', main_c)
        self.assertIn('electronic alignment must be rechecked', main_c)
        self.assertIn('SharpCap will open the selected camera', main_c)

    # ---- E: astronomical state invalidation ------------------------------
    def test_e_camera_change_clears_old_astronomy_state(self):
        main_c = self.read('main.c')
        reset = self.section(main_c, 'static void camera_reset_astro_state_locked',
                             'static void camera_reset_controls_locked')
        for marker in ('s_state.img_w = 0;', 's_state.img_h = 0;',
                       's_state.cam_w = 0;', 's_state.cam_h = 0;',
                       's_state.overlay_valid = false;',
                       's_state.target_n = 0;', 's_state.solution_id[0]',
                       's_state.validity_seen = false;',
                       'memset(&s_state.angular_scale, 0, sizeof(s_state.angular_scale))',
                       's_state.optics.have_current_geometry = false;',
                       's_state.optics.active_point_valid = false;',
                       '"uncalibrated"', 's_overlay_epoch++',
                       'lock_clear_position_locked(&s_state.lock)'):
            self.assertIn(marker, reset)
        # Target lock identity survives; position/offset fields are cleared.
        self.assertNotIn('target_lock_clear', reset)
        self.assertNotIn('lock.active = false', reset)
        self.assertNotIn('lk->id[0]', main_c[main_c.index(
            'static void lock_clear_position_locked'):main_c.index(
            'static bool target_lock_set')])
        controls = self.section(main_c, 'static void camera_reset_controls_locked',
                                'static volatile bool s_camera_actual_changed')
        for marker in ('s_state.exp_avail = false;', 's_state.exp_n = 0;',
                       's_state.gain_avail = false;', 's_state.gain_n = 0;',
                       's_state.gain_range_known = false;'):
            self.assertIn(marker, controls)
        parse = self.section(main_c, 'static bool parse_camera_result',
                             'static void camera_post_snapshot_service(void);')
        self.assertIn('camera_reset_astro_state_locked();', parse)
        self.assertIn('camera_reset_controls_locked();', parse)
        self.assertIn('s_state.camera_actual_name', parse)
        self.assertIn('s_state.camera_device_id', parse)
        self.assertIn('s_camera_actual_changed = true;', parse)
        post = self.section(main_c, 'static void camera_post_snapshot_service(void)\n{',
                            '/* Read-only mount.status poll')
        self.assertIn('target_lock_force_recheck();', post)
        self.assertIn('refresh_optics_profiles();', post)
        self.assertIn('refresh_angular_scale();', post)
        # Old image hidden until a new-camera frame arrives.
        upd = self.section(main_c, 'static void update_ui', 'static void usb_device_init')
        self.assertIn('lv_obj_add_flag(g_img, LV_OBJ_FLAG_HIDDEN);', upd)
        # Explicit camera selection clears astro state before waiting frame.
        finalize = self.section(main_c, 'static void camera_finalize_target_confirmed',
                                'static void camera_finalize_external_actual')
        self.assertIn('camera_reset_astro_state_locked();', finalize)
        self.assertNotIn('camera_reset_controls_locked();', finalize)

    # ---- F: mount status read-only linkage -------------------------------
    def test_f_mount_status_is_read_only_and_evidence_based(self):
        main_c = self.read('main.c')
        poll = self.section(main_c, 'static void refresh_mount_status',
                            'static void camera_mark_mount_checking')
        self.assertIn('gateway_command("mount.status"', poll)
        self.assertIn('"selected"', poll)
        self.assertIn('"connected_confirmed"', poll)
        self.assertIn('"disconnected_confirmed"', poll)
        self.assertIn('finder_camera_classify_mount', poll)
        # No mount/focuser control command anywhere on the device side.
        blob = main_c + self.read('usb_link.c')
        for forbidden in ('mount.connect', 'mount.disconnect', 'mount.goto',
                          'mount.sync', 'mount.tracking', 'mount.jog',
                          'mount.stop', 'mount.unpark', 'focuser.connect',
                          'focuser.disconnect', 'focuser.move', 'focuser.stop'):
            self.assertNotIn(forbidden, blob)
        # Startup panel and System Status surface real mount state.
        for marker in ('g_startup_mount_val', 'STARTING HARDWARE',
                       'g_sys_cam_vals[1]', '"Mount"',
                       'finder_camera_mount_state_text'):
            self.assertIn(marker, main_c)
        # Camera success is not treated as mount connected: mount comes only
        # from the independent mount.status readback.
        self.assertIn('s_state.mount_state = (uint8_t)state;', poll)
        self.assertIn('s_state.mount_poll_ok = response_ok;', poll)

    # ---- Last-used preference / hardware linkage docs --------------------
    def test_last_used_preference_is_separate_and_never_auto_open(self):
        main_c = self.read('main.c')
        cfg = self.read('finder_config.h')
        store = self.read('finder_camera_store.c')
        self.assertIn('#define FINDER_CAMERA_PREF_NVS_KEY "camera"', cfg)
        self.assertIn('FINDER_NVS_PREFS_NS', store)
        self.assertIn('FINDER_CAMERA_PREF_NVS_KEY', store)
        self.assertNotIn('FINDER_NVS_LINK_NS', store)
        self.assertNotIn('secret', store.lower())
        # Saved only after actual camera.get confirms the requested target.
        finalize = self.section(main_c, 'static void camera_finalize_target_confirmed',
                                'static void camera_finalize_external_actual')
        self.assertIn('camera_pref_save(&pref);', finalize)
        external = self.section(main_c, 'static void camera_finalize_external_actual',
                                'static void camera_reconcile_unconfirmed_once')
        self.assertNotIn('camera_pref_save', external)
        # Boot only loads the preference; it never selects/opens a camera.
        app = self.section(main_c, 'void app_main(void)', 'while (true)')
        self.assertIn('finder_camera_init(&s_camera_model);', app)
        self.assertIn('camera_pref_load_into_model();', app)
        self.assertNotIn('camera.select', app)
        self.assertNotIn('camera_perform_open', app)
        # Mounted/failed/rejected selection does not overwrite the preference.
        perform = self.section(main_c, 'static void camera_perform_open',
                               'static void camera_abort_attempt')
        fail_block = perform[perform.index('Definitive refusal'):
                             perform.index('finder_camera_note_selected')]
        self.assertNotIn('camera_pref_save', fail_block)
        # Model host tests cover ambiguous duplicate names and absent camera.
        model_test = (HOST / 'test_finder_camera.c').read_text(encoding='utf-8')
        self.assertIn('Name-only preference with duplicate names is ambiguous', model_test)
        self.assertIn('Absent last-used falls back to the normal list order', model_test)

    def test_clean_install_manifest_does_not_package_dev_firmware(self):
        manifest = (ROOT / 'packaging' / 'package-files.txt').read_text(encoding='utf-8')
        for line in manifest.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith('#'):
                continue
            self.assertNotIn('firmware/', stripped)
            self.assertNotIn('internal/', stripped)
            self.assertNotIn('finder_camera', stripped)
        for packaged in ('bridge/sharpcap_control.py', 'bridge/control_preview.py',
                         'bridge/usb_link.py', 'tests/test_usb_link.py'):
            self.assertIn(packaged, manifest)


if __name__ == '__main__':
    unittest.main()
