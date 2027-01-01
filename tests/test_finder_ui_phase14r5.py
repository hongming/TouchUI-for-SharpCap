"""Phase 14R5: status and refresh (R12 external motion/expiry, frame identity,
polling coalescing/attribution, single-pass image traversal, renewal classes).

Host/simulated tests only; no firmware flash, hardware, camera, mount or sky.
Hardware timing/visual/renewal pause remains NOT_MEASURED.
"""
import shutil
import subprocess
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FW = ROOT / 'firmware'
MAIN = FW / 'main'


def _compiler():
    for name in ('cc', 'clang', 'gcc'):
        found = shutil.which(name)
        if found:
            return found
    return None


@unittest.skipUnless((MAIN / 'finder_validity.c').is_file(), 'firmware tree not present')
class Phase14R5HostCTests(unittest.TestCase):
    def _run(self, output, sources):
        cc = _compiler()
        if cc is None:
            self.skipTest('no host C compiler available')
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / 'test_exe'
            cmd = [cc, '-std=c11', '-Wall', '-Wextra', '-Werror',
                   '-I', str(MAIN)] + [str(s) for s in sources] + ['-o', str(exe)]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn(output, run.stdout)

    def test_r12_board_validity_expiry(self):
        self._run('finder_validity: all checks passed', [
            MAIN / 'finder_validity.c', FW / 'host_tests' / 'test_finder_validity.c'])

    def test_poll_policy_merges_overlay_validity_refresh(self):
        self._run('finder_poll_policy: all checks passed', [
            MAIN / 'finder_poll_policy.c', FW / 'host_tests' / 'test_finder_poll_policy.c'])

    def test_preview_renewal_classification(self):
        self._run('finder_preview_policy: all checks passed', [
            MAIN / 'finder_preview_policy.c', FW / 'host_tests' / 'test_finder_preview_policy.c'])

    def test_single_pass_red_and_orientation_equivalence(self):
        self._run('finder_image_transform: all checks passed', [
            MAIN / 'finder_orientation.c', MAIN / 'finder_red_preview.c',
            MAIN / 'finder_image_transform.c',
            FW / 'host_tests' / 'test_finder_image_transform.c'])

    def test_preview_identity_vs_jpeg_vs_rendered(self):
        self._run('finder_preview_identity: all checks passed', [
            MAIN / 'finder_diag.c', FW / 'host_tests' / 'test_finder_preview_identity.c',
            '-lm'])


class R12MountObservationTests(unittest.TestCase):
    def _snapshot(self, selected=True, identity=None, connected=True,
                  disconnected_confirmed=False, slewing=False, tracking=True,
                  slewing_readable=True, tracking_readable=True):
        return {
            'selected': selected,
            'identity': identity if identity is not None else {
                'mount_name': 'Mount A', 'driver_name': 'Driver A',
                'driver_description': 'Desc', 'driver_info': 'Info',
                'driver_version': '1.0', 'ascom_type': 'ASCOM',
                'mount_object_id': '10', 'ascom_object_id': '20'},
            'state': {'connected': connected, 'slewing': slewing, 'tracking': tracking},
            'connection': {
                'connected': connected, 'connected_readable': True,
                'disconnected_confirmed': disconnected_confirmed,
                'slewing': slewing, 'slewing_readable': slewing_readable,
                'tracking': tracking, 'tracking_readable': tracking_readable,
            },
        }

    def test_unreadable_flags_are_unknown_not_stationary(self):
        from bridge.solve_validity import (external_motion_invalidation,
                                           observe_mount_snapshot)
        raw = {'selected': True, 'identity': self._snapshot()['identity']}
        obs = observe_mount_snapshot(raw)
        self.assertTrue(obs['readable'])
        self.assertFalse(obs['slewing_readable'])
        self.assertIsNone(obs['slewing'])
        self.assertFalse(obs['tracking_readable'])
        self.assertIsNone(external_motion_invalidation(obs, obs))
        self.assertIsNone(observe_mount_snapshot(None)['connected'])

    def test_external_slew_disconnect_identity_and_tracking_change(self):
        from bridge.solve_validity import (external_motion_invalidation,
                                           observe_mount_snapshot)
        base = observe_mount_snapshot(self._snapshot())
        # External GoTo / hand-controller slew becomes observable.
        slew = observe_mount_snapshot(self._snapshot(slewing=True))
        self.assertEqual(external_motion_invalidation(slew, base),
                         'mount_motion_observed')
        # Mount disconnect (confirmed readback).
        off = observe_mount_snapshot(self._snapshot(
            connected=False, disconnected_confirmed=True))
        self.assertEqual(external_motion_invalidation(off, base),
                         'mount_disconnected')
        # Mount selection lost.
        lost = observe_mount_snapshot(self._snapshot(selected=False))
        self.assertEqual(external_motion_invalidation(lost, base),
                         'mount_disconnected')
        # Same name/driver but different device object/identity.
        changed_identity = dict(self._snapshot()['identity'],
                                mount_object_id='99')
        changed = observe_mount_snapshot(self._snapshot(identity=changed_identity))
        self.assertEqual(external_motion_invalidation(changed, base),
                         'mount_changed')
        # External Tracking toggle.
        untracked = observe_mount_snapshot(self._snapshot(tracking=False))
        self.assertEqual(external_motion_invalidation(untracked, base),
                         'mount_tracking_changed')
        # Unchanged readable observation stays allowed.
        self.assertIsNone(external_motion_invalidation(base, base))
        # No baseline: an observed slew is still invalidating.
        self.assertEqual(external_motion_invalidation(slew, None),
                         'mount_motion_observed')

    def _load_adapter(self):
        fake_system = types.ModuleType('System')
        fake_system.Action = object
        with unittest.mock.patch.dict('sys.modules', {'System': fake_system}):
            import sys
            sys.modules.pop('bridge.sharpcap_control', None)
            from bridge import sharpcap_control
        return sharpcap_control

    def test_adapter_observes_external_motion_and_inflight_solve(self):
        module = self._load_adapter()
        from bridge.solve_validity import (SolveValidityTracker,
                                           binding_from_frame,
                                           observe_mount_snapshot)
        adapter = object.__new__(module.SharpCapControlAdapter)
        adapter.invoke = lambda fn: fn()
        adapter.solution_validity = SolveValidityTracker()
        raw = self._snapshot()
        adapter._read_mount_observation_native = (
            lambda: observe_mount_snapshot(raw))
        frame = {'camera': 'Test Camera 1', 'frame_index': 1,
                 'frame_end_utc': '2026-12-27T00:00:00Z', 'width': 1280,
                 'height': 960, 'bit_depth': 8, 'colour_space': 'RGB24',
                 'binning': None}
        binding = binding_from_frame(frame)
        adapter._after_identify_started(binding)
        adapter.solution_validity.solve_succeeded(
            'sol-1', 'provider_wcs', None, adapter.solution_validity.clock())
        self.assertEqual(adapter.solution_validity.state, 'FRESH')
        # External slew observed while FRESH invalidates the old mapping.
        raw['connection']['slewing'] = True
        raw['state']['slewing'] = True
        adapter._observe_solution_motion_native()
        snap = adapter.solution_validity.snapshot()
        self.assertEqual(snap['state'], 'STALE')
        self.assertEqual(snap['reason'], 'mount_motion_observed')
        # External motion seen while SOLVING makes the eventual result STALE.
        adapter.solution_validity = SolveValidityTracker()
        raw['connection']['slewing'] = False
        raw['state']['slewing'] = False
        adapter._after_identify_started(binding)
        raw['connection']['slewing'] = True
        adapter._observe_solution_motion_native()
        adapter.solution_validity.solve_succeeded('sol-2', 'provider_wcs')
        self.assertEqual(adapter.solution_validity.state, 'STALE')
        self.assertEqual(adapter.solution_validity.state, 'STALE')

    def test_adapter_refresh_geometry_observes_mount_in_one_ui_callback(self):
        module = self._load_adapter()
        from bridge.solve_validity import (SolveValidityTracker,
                                           binding_from_frame,
                                           observe_mount_snapshot)
        adapter = object.__new__(module.SharpCapControlAdapter)
        calls = []
        adapter.invoke = lambda fn: (calls.append(1), fn())[1]
        adapter.solution_validity = SolveValidityTracker()
        frame = {'camera': 'Test Camera 1', 'frame_index': 1,
                 'frame_end_utc': '2026-12-27T00:00:00Z', 'width': 1280,
                 'height': 960, 'bit_depth': 8, 'colour_space': 'RGB24',
                 'binning': None}
        adapter._sky_frame_native = lambda: {'frame': frame, 'frame_id': 'f1'}
        raw = self._snapshot()
        adapter._read_mount_observation_native = (
            lambda: observe_mount_snapshot(raw))
        binding = binding_from_frame(frame)
        adapter._after_identify_started(binding)
        adapter.solution_validity.solve_succeeded('sol-1', 'provider_wcs')
        raw['connection']['slewing'] = True
        raw['state']['slewing'] = True
        adapter._refresh_solution_geometry()
        self.assertEqual(adapter.solution_validity.state, 'STALE')
        self.assertEqual(adapter.solution_validity.snapshot()['reason'],
                         'mount_motion_observed')
        # One invoke for the frame+mount observation after baseline capture.
        self.assertGreaterEqual(len(calls), 2)


@unittest.skipUnless((MAIN / 'main.c').is_file(), 'firmware tree not present')
class Phase14R5FirmwareStaticTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding='utf-8')

    def section(self, src, start, end):
        i = src.index(start)
        return src[i:src.index(end, i)]

    def test_r12_board_timer_and_link_loss_withdraw_mapping(self):
        main_c = self.read('main.c')
        cfg = self.read('finder_config.h')
        self.assertIn('#define FINDER_VALIDITY_TTL_MS   90000', cfg)
        self.assertIn('#define FINDER_VALIDITY_HOST_GRACE_MS 15000', cfg)
        check = self.section(main_c, 'static bool check_validity_expiry',
                             'static void validity_clear_on_link_loss')
        for token in ('finder_validity_evaluate(', 'FINDER_VALIDITY_TTL_MS',
                      'FINDER_VALIDITY_HOST_GRACE_MS', 'lock_clear_position_locked',
                      's_state.overlay_valid = false;', 's_state.target_n = 0;'):
            self.assertIn(token, check)
        # Target name/identity stays; only projection/offset trust is cleared.
        self.assertNotIn('lock_clear_identity', check)
        apply = self.section(main_c, 'static void apply_validity_json',
                              'static bool check_validity_expiry')
        self.assertIn('s_state.validity_last_host_ok_ms = now_ms;', apply)
        self.assertIn('link_lost_re_solve_required', apply)
        self.assertIn('s_state.validity_requires_resolve', apply)
        link = self.section(main_c, 'static void validity_clear_on_link_loss',
                            'static bool parse_solve_coords')
        self.assertIn('link_lost', link)
        self.assertIn('lock_clear_position_locked', link)
        self.assertIn('s_state.solution_state = SOLVE_VAL_UNKNOWN;', link)
        self.assertIn('s_state.validity_rejected_id', link)
        self.assertIn('s_state.validity_requires_resolve = true;', link)
        tasks = self.section(main_c, 'static void cmd_task',
                             'static uint8_t *decode_jpeg')
        self.assertIn('validity_clear_on_link_loss();', tasks)
        self.assertIn('check_validity_expiry();', tasks)
        self.assertIn('finder_poll_validity_due(last_validity_ms, 0, validity_now_ms,',
                      tasks)
        self.assertIn('VALIDITY_POLL_MS', tasks)
        self.assertIn('"link_lost"', main_c)

    def test_frame_identity_and_renewal_metrics_are_distinct(self):
        main_c = self.read('main.c')
        diag_h = self.read('finder_diag.h')
        diag_c = self.read('finder_diag.c')
        for field in ('jpeg_frames', 'rendered_frames', 'meta_only_frames',
                      'source_changes', 'last_render_ms'):
            self.assertIn(field, diag_h)
            self.assertIn(field, diag_c)
        self.assertIn('finder_pv_note_update(', diag_h)
        upd = self.section(diag_c, 'void finder_pv_note_update(',
                           'void finder_pv_note_frame(')
        self.assertIn('p->have_jpeg = true;', upd)
        self.assertIn('p->last_jpeg_ms = now_ms;', upd)
        self.assertIn('p->rendered_frames++;', upd)
        self.assertIn('p->meta_only_frames++;', upd)
        self.assertIn('p->source_changes++;', upd)
        # Repeat metadata path cannot claim JPEG or a re-render.
        preview = self.section(main_c, 'static void preview_task',
                               '/* ---------- UI ---------- */')
        block = self.section(preview, 'if (s_jpeg_len == 0) {', 'int w = 0, h = 0;')
        self.assertIn('pv_health_update(repeat_now_ms, &meta, false, false);', block)
        self.assertIn('preview_note_frame(&meta, repeat_now_ms);', block)
        self.assertNotIn('decode_jpeg', block)
        self.assertNotIn('bsp_display_lock', block)
        # Renewal classification and visible pause/recovery fields.
        for token in ('finder_preview_renew_kind(status, resp.body)',
                      'perf_preview_note_renew(', 'perf_preview_note_manual_restart(',
                      'perf_preview_note_start_fail(', 'pv_state',
                      'src_chg=', 'rendered=', 'renew_exp=', 'renew_lost=',
                      'renew_other=', 'manual_restart=', 'start_fail=',
                      'renew_pause_avg=', 'recover_avg=', 'fidx_known=',
                      'last_fidx=', 'finder_renew_timing_begin(',
                      'finder_renew_timing_rendered('):
            self.assertIn(token, main_c)
        # X-Frame-Index is optional diagnostic metadata only.
        meta = self.section(main_c, 'static void parse_preview_meta',
                            'static void preview_note_frame')
        self.assertIn('X-Frame-Index', meta)
        host = (ROOT / 'bridge' / 'control_preview.py').read_text(encoding='utf-8')
        self.assertIn("handler.send_header('X-Frame-Index'", host)

    def test_polling_categories_are_separate_and_overlay_supplies_validity(self):
        main_c = self.read('main.c')
        perf = self.section(main_c, '/* ---------- opt-in performance diagnostics',
                            '/* ---------- Phase 06: optical equipment profiles')
        for token in ('PERF_OP_CAMERA_LIST', 'PERF_OP_MOUNT', 'PERF_OP_DIAG',
                      'PERF_OP_SOLVE', 'PERF_OP_ASSIST', 'PERF_OP_OPTICS',
                      'PERF_OP_ANGULAR', 'PERF_OP_TARGET_LOCK',
                      'cmd_poll', 'list=', 'mount=', 'diag=', 'optics=',
                      'angular=', 'lock=', 'assist='):
            self.assertIn(token, perf)
        tasks = self.section(main_c, 'static void cmd_task',
                             'static uint8_t *decode_jpeg')
        self.assertIn('PERF_OP_CAMERA_LIST', tasks)
        self.assertIn('PERF_OP_MOUNT', tasks)
        self.assertIn('PERF_OP_DIAG', tasks)
        self.assertIn('PERF_OP_OPTICS', tasks)
        self.assertIn('PERF_OP_ANGULAR', tasks)
        self.assertIn('PERF_OP_TARGET_LOCK', tasks)
        self.assertIn('bool can_overlay = overlay && g_screen_on && !g_preview_pause && !g_calibrating;',
                      tasks)
        self.assertIn('can_overlay && last_overlay == 0', tasks)
        self.assertIn('can_overlay && (now - last_overlay)', tasks)
        # Overlay responses call apply_validity_json, which updates the shared
        # validity_last_host_ok_ms used by the periodic validity scheduler.
        overlay = self.section(main_c, 'static void refresh_overlay',
                               'typedef struct {\n    char frame_end[48];')
        self.assertIn('apply_validity_json(validity, false);', overlay)

    def test_image_traversal_single_pass_and_buffer_ownership(self):
        main_c = self.read('main.c')
        cmake = self.read('CMakeLists.txt')
        for name in ('"finder_validity.c"', '"finder_poll_policy.c"',
                     '"finder_preview_policy.c"', '"finder_image_transform.c"'):
            self.assertIn(name, cmake)
        preview = self.section(main_c, 'static void preview_task',
                               '/* ---------- UI ---------- */')
        self.assertIn('uint8_t *dst = (g_displayed_buf == g_img_buf_a) ? g_img_buf_b : g_img_buf_a;',
                      preview)
        self.assertIn('bool direct_identity = finder_image_transform_identity(&orient) && !red_mode;',
                      preview)
        self.assertIn('uint8_t *decode_target = direct_identity ? dst : g_decode_buf;', preview)
        self.assertIn('decode_jpeg(s_jpeg_buf, s_jpeg_len, decode_target,', preview)
        self.assertIn('finder_transform_rgb565((const uint16_t *)pixels, w, h,', preview)
        self.assertLess(preview.index('if (!direct_identity)'),
                        preview.index('g_displayed_buf = dst;'))
        self.assertEqual(main_c.count('heap_caps_aligned_alloc(64, PREVIEW_BUF_BYTES'), 3)
        decode = self.section(main_c, 'static uint8_t *decode_jpeg(',
                              'static const cJSON *meta_header_ci(')
        self.assertIn('uint8_t *out_buffer', decode)
        self.assertIn('uint8_t *buffer = out_buffer != NULL ? out_buffer : g_decode_buf;',
                      decode)
        self.assertIn('decode_jpeg_native_attempt(jpeg, len,', decode)
        self.assertIn('out_buffer != NULL ? out_buffer : g_decode_buf,', decode)
        # Transform module itself has no dynamic allocation and preserves src.
        transform = (MAIN / 'finder_image_transform.c').read_text(encoding='utf-8')
        self.assertNotIn('malloc', transform)
        self.assertIn('finder_red_luminance_rgb565', transform)


if __name__ == '__main__':
    unittest.main()
