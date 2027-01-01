"""V0.4 Phase 11 host diagnostics / System Status firmware static + host C tests.

Compiles and runs the pure-C diagnostics model test and checks the ESP32
System Status page, diagnostics polling, preview health wiring and safety
boundaries.  Does not require ESP-IDF, hardware, camera or sky.
"""
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIN = ROOT / 'firmware' / 'main'
HOST = ROOT / 'firmware' / 'host_tests'


@unittest.skipUnless((MAIN / 'finder_diag.c').is_file(),
                     'firmware tree not present')
class Phase11DiagModelTests(unittest.TestCase):
    def test_host_diag_model_compiles_and_passes(self):
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / 'test_finder_diag'
            subprocess.run(
                ['cc', '-std=c11', '-Wall', '-Wextra', '-Werror',
                 '-I', str(MAIN), str(HOST / 'test_finder_diag.c'),
                 str(MAIN / 'finder_diag.c'), '-lm', '-o', str(exe)],
                check=True)
            result = subprocess.run([str(exe)], check=True,
                                    capture_output=True, text=True)
            self.assertIn('finder_diag: all checks passed', result.stdout)

    def test_host_test_covers_required_scenarios(self):
        text = (HOST / 'test_finder_diag.c').read_text(encoding='utf-8')
        for marker in (
                'WAITING_FOR_HOST', 'USB_CONNECTED', 'PAIRING_REQUIRED',
                'AUTHENTICATING', 'HOST_CONNECTED', 'GATEWAY_STARTING',
                'GATEWAY_OFFLINE', 'SHARPCAP_OFFLINE', 'SHARPCAP_UNAVAILABLE',
                'ADAPTER_UNAVAILABLE', 'NO_CAMERA', 'WAITING_CAMERA',
                'CAMERA_READY', 'STARTING_PREVIEW', 'RESTORING_PREVIEW',
                'PREVIEW_DELAYED', 'PREVIEW_FROZEN', 'RECONNECTING',
                'FINDER_PRIMARY_READY', 'FINDER_PVSTATE_WAITING',
                'long-1', 'decode_errors', 'transport_errors',
                'FINDER_DIAG_LINK_REVOKED', 'transport_epoch = 8',
                'protocol_version = 0', 'finder_msg_should_replace'):
            self.assertIn(marker, text)


@unittest.skipUnless((MAIN / 'main.c').is_file(), 'firmware tree not present')
class Phase11FirmwareStaticTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding='utf-8')

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    def test_diag_module_built_and_protocol_command_used(self):
        cmake = (MAIN / 'CMakeLists.txt').read_text(encoding='utf-8')
        self.assertIn('"finder_diag.c"', cmake)
        cfg = self.read('finder_config.h')
        for line in ('#define FINDER_DIAG_POLL_MS           5000',
                     '#define FINDER_DIAG_POLL_DEGRADED_MS  1500',
                     '#define FINDER_DIAG_TIMEOUT_MS        2000'):
            self.assertIn(line, cfg)
        main_c = self.read('main.c')
        self.assertIn('#include "finder_diag.h"', main_c)
        poll = self.section(main_c, 'static void poll_diagnostics_once',
                            'static uint32_t diag_poll_interval_ms')
        self.assertIn('"{\\"command\\":\\"host.diagnostics\\",\\"params\\":{}}"', poll)
        self.assertIn('finder_diag_host_apply(&s_diag_host, &h)', poll)
        self.assertIn('finder_pv_reset(&s_pv_health)', poll)
        self.assertIn('resp.status == 403', poll)   # old relay: safe fallback
        self.assertIn('resp.status == 401', poll)
        self.assertIn('h.protocol_version < 1u', poll)
        interval = self.section(main_c, 'static uint32_t diag_poll_interval_ms',
                                'static bool json_copy_point')
        self.assertIn('FINDER_DIAG_POLL_DEGRADED_MS', interval)
        self.assertIn('FINDER_DIAG_POLL_MS', interval)
        self.assertIn('s_sys_open', interval)
        # 4-second camera poll unchanged; diagnostics uses its own timer.
        self.assertIn('#define CAMERA_REFRESH_MS        4000', cfg)
        cmd = self.section(main_c, 'static void cmd_task', 'static uint8_t *decode_jpeg')
        self.assertIn('poll_diagnostics_once();', cmd)
        self.assertIn('diag_poll_interval_ms()', cmd)
        self.assertIn('FINDER_DIAG_USB_SILENCE_MS', cmd)
        self.assertIn('finder_diag_host_clear(&s_diag_host)', cmd)

    def test_preview_health_metrics_wired(self):
        main_c = self.read('main.c')
        task = self.section(main_c, 'static void preview_task', 'static void send_ui_cmd_gen')
        for call in ('pv_health_session_start(', 'pv_health_session_end(',
                     'pv_health_frame(', 'pv_health_decode_error(',
                     'pv_health_transport_error(', 'pv_health_resume(',
                     'pv_health_reset('):
            self.assertIn(call, task)
        # Duplicate (repeat meta) frames refresh local update age, never a new source.
        self.assertIn('pv_health_update(repeat_now_ms, &meta, false, false);', task)
        # Retry preview restarts only this device's own session id.
        self.assertIn('s_preview_retry_gen', task)
        self.assertIn('\\"session_id\\":\\"%s\\"', task)
        self.assertIn('FINDER_PREVIEW_OWNER', task)
        self.assertIn('session[0] = \'\\0\';', task)
        self.assertNotIn('live_preview.stop_all', main_c)
        diag_h = self.read('finder_diag.h')
        self.assertIn('new_frame_age_ms', diag_h)
        self.assertIn('source_fps_known', diag_h)
        self.assertIn('decode_errors', diag_h)
        self.assertIn('transport_errors', diag_h)
        self.assertIn('FINDER_DIAG_PV_WINDOW_MS       5000', diag_h)

    def test_system_status_page_in_settings_not_dock(self):
        main_c = self.read('main.c')
        settings = self.section(main_c, 'static void build_settings_modal',
                                'static void build_overlay_modal')
        self.assertIn('"System Status..."', settings)
        self.assertIn('sys_page_open_cb', settings)
        build = self.section(main_c, 'static void build_ui', 'static const char *solution_state_name')
        self.assertIn('build_sys_status_modal(scr);', build)
        self.assertEqual(build.count('make_button(g_dock, '), 3)
        self.assertNotIn('"System Status"', build)
        sys = self.section(main_c, 'static void build_sys_status_modal(lv_obj_t *scr)\n{',
                           '/* ---------- Phase 08: target lock UI')
        for text in ('"System Status"', '"CONNECTION"', '"CAMERA"', '"DEVICE"',
                     '"Refresh status"', '"Retry preview"',
                     '"USB"', '"Relay"', '"Auth"', '"Gateway"', '"SharpCap"',
                     '"Adapter"', '"Last error"', '"Camera"', '"Exposure"',
                     '"Gain"', '"Preview"', '"Frame age"', '"Update FPS"',
                     '"Source FPS"', '"Errors"', '"Firmware"', '"Adapter build"',
                     '"Uptime"', '"Free heap"', '"Free PSRAM"'):
            self.assertIn(text, sys)
        refresh = self.section(main_c, 'static void refresh_sys_status_ui',
                               'static void sys_refresh_cb')
        # Data come from live state; missing values are N/A / Unknown, never 0.
        self.assertIn('snap->exp_avail', refresh)
        self.assertIn('snap->gain_avail', refresh)
        self.assertIn('"N/A"', refresh)
        self.assertIn('"Unknown"', refresh)
        self.assertIn('FINDER_FIRMWARE_VERSION', refresh)
        self.assertIn('heap_caps_get_free_size(MALLOC_CAP_SPIRAM)', refresh)
        self.assertIn('heap_caps_get_free_size(MALLOC_CAP_8BIT)', refresh)
        self.assertIn('esp_timer_get_time() / 1000000LL', refresh)
        self.assertIn('new_frame_age_ms', refresh)
        self.assertIn('source_fps_known', refresh)
        self.assertIn('decode_errors', refresh)
        self.assertIn('transport_errors', refresh)

    def test_system_status_actions_and_theme(self):
        main_c = self.read('main.c')
        open_cb = self.section(main_c, 'static void sys_page_open_cb',
                               'static void sys_page_back_cb')
        # Preview keeps running while System Status is open (live status/retry).
        self.assertIn('g_preview_pause = false;', open_cb)
        self.assertIn('s_sys_open = true;', open_cb)
        self.assertIn('s_diag_refresh_now = true;', open_cb)
        self.assertIn('s_camera_refresh_now = true;', open_cb)
        back_cb = self.section(main_c, 'static void sys_page_back_cb',
                               'static void sys_make_row')
        self.assertIn('s_sys_open = false;', back_cb)
        self.assertIn('g_preview_pause = true;', back_cb)
        retry = self.section(main_c, 'static void sys_retry_preview_cb',
                             'static void sys_page_open_cb')
        self.assertIn('s_preview_retry_gen++;', retry)
        self.assertIn('LINK_STATE_PAIRED', retry)
        refresh_cb = self.section(main_c, 'static void sys_refresh_cb',
                                  'static void sys_retry_preview_cb')
        self.assertIn('s_diag_refresh_now = true;', refresh_cb)
        self.assertIn('s_camera_refresh_now = true;', refresh_cb)
        theme = self.section(main_c, 'static void apply_theme_static', 'static void apply_theme(')
        self.assertIn('g_sys_modal', theme)
        self.assertIn('g_sys_panel', theme)
        modal = self.section(main_c, 'static bool modal_any_open',
                             'static const uint16_t k_autooff_values')
        self.assertIn('sys_page', modal)
        # Forbidden host actions are never added to the diagnostics UI.
        for forbidden in ('Restart SharpCap', 'Restart Windows', 'restart_gateway',
                          'SharpCap.exe', 'taskkill', 'mount.goto', 'camera.set'):
            self.assertNotIn(forbidden, main_c[main_c.index('static void sys_refresh_cb'):
                                               main_c.index('static void sys_make_row')])

    def test_status_bar_primary_prompt_and_priority_messages(self):
        main_c = self.read('main.c')
        upd = self.section(main_c, 'static void update_ui', 'static void usb_device_init')
        self.assertIn('finder_diag_primary_text(diag_report.primary)', upd)
        self.assertIn('finder_diag_primary_role(diag_report.primary)', upd)
        # Pairing code remains visible while unpaired.
        self.assertIn('"Pair %s"', upd)
        self.assertIn('finder_diag_compute(', main_c)
        msg = self.section(main_c, 'static void state_set_message_prio',
                           '/* Clear only the untrusted position/offset')
        self.assertIn('finder_msg_should_replace(s_msg_prio, prio)', msg)
        self.assertIn('s_msg_prio = FINDER_MSG_PRIO_ASSIST;', msg)
        self.assertIn('finder_msg_should_clear(s_msg_prio, max_prio)', msg)
        self.assertIn('FINDER_MSG_PRIO_PREVIEW', upd)
        self.assertIn('"Restoring preview..."', upd)
        self.assertIn('"Reconnecting..."', upd)
        self.assertIn('"Gateway offline"', upd)
        self.assertIn('"Adapter unavailable"', upd)

    def test_device_status_uses_only_read_only_evidence(self):
        main_c = self.read('main.c')
        # Diagnostics/camera evidence is parsed from camera.get and host.diagnostics.
        self.assertIn('json_copy_string(result, "gateway_status"', main_c)
        self.assertIn('json_copy_string(result, "sharpcap_status"', main_c)
        self.assertIn('json_copy_string(result, "adapter_status"', main_c)
        self.assertIn('json_copy_string(result, "last_error_category"', main_c)
        # Adapter build comes from relay/camera.get metadata (secret-free).
        self.assertIn('"adapter_build"', main_c)
        self.assertIn('cJSON_GetObjectItem(result, "build")', main_c)
        self.assertIn('usb_link_last_auth_error_ms()', main_c)
        self.assertIn('usb_link_last_ok_rx_ms()', main_c)


class Phase11BridgeAndManifestTests(unittest.TestCase):
    def read(self, relative):
        return (ROOT / relative).read_text(encoding='utf-8')

    def test_diagnostics_not_forwarded_to_gateway_allowlists(self):
        from bridge import usb_link
        from bridge.control_api import CONTROL_ALLOWED_COMMANDS
        self.assertNotIn('host.diagnostics', usb_link.DEVICE_ALLOWED_COMMANDS)
        self.assertNotIn('host.diagnostics', CONTROL_ALLOWED_COMMANDS)
        usb = self.read('bridge/usb_link.py')
        self.assertIn('host_diagnostics.DIAGNOSTICS_COMMAND', usb)
        self.assertIn('_serve_diagnostics', usb)
        self.assertIn('_track_forward', usb)
        hd = self.read('bridge/host_diagnostics.py')
        for field in ('protocol_version', 'relay_status', 'gateway_status',
                      'sharpcap_status', 'adapter_status', 'adapter_build',
                      'camera_status', 'camera_name', 'preview_status',
                      'last_frame_age', 'last_error_category'):
            self.assertIn("'%s'" % field, hd)

    @unittest.skipUnless((ROOT / 'packaging' / 'package-files.txt').is_file(),
                         'source tree only (manifest not shipped)')
    def test_package_manifest_includes_phase11_files(self):
        manifest = self.read('packaging/package-files.txt')
        for entry in ('bridge/host_diagnostics.py => bridge/host_diagnostics.py',
                      'tests/test_host_diagnostics.py => tests/test_host_diagnostics.py',
                      'tests/test_finder_ui_phase11.py => tests/test_finder_ui_phase11.py'):
            self.assertIn(entry, manifest)


if __name__ == '__main__':
    unittest.main()
