"""Static contract checks for the no-image /control page.

The control page is deliberately allowed to use only the basic camera, display,
mount-jog and catalog commands.  These checks fail if an image/session command
is ever wired into it, or if the mount lease safety is removed.
"""
import unittest
from pathlib import Path

PAGE = Path(__file__).resolve().parents[1] / 'bridge' / 'control_panel.html'


class ControlPageContractTests(unittest.TestCase):
    def setUp(self):
        self.text = PAGE.read_text(encoding='utf-8')

    def test_page_has_no_image_or_preview_commands(self):
        for needle in ('/api/preview', 'preview.', 'camera.mode',
                       'annotation.overlay', 'annotation.calibrate',
                       'solve.', '<img', '<canvas', 'mjpeg'):
            self.assertNotIn(needle, self.text)

    def test_token_is_memory_only(self):
        self.assertIn("token: ''", self.text)
        self.assertNotIn('sessionStorage', self.text)
        self.assertNotIn('document.cookie', self.text)
        storage_lines = [line for line in self.text.splitlines() if 'localStorage' in line]
        self.assertTrue(storage_lines)
        for line in storage_lines:
            self.assertNotIn('token', line.lower())

    def test_page_has_landscape_layout_and_theme_toggle(self):
        self.assertIn('id="themeBtn"', self.text)
        self.assertIn('data-theme="light"', self.text)
        self.assertIn('grid-template-columns: repeat(3, minmax(0, 1fr))', self.text)
        self.assertIn('@media (max-width: 999px)', self.text)
        self.assertIn('justify-content: center', self.text)
        self.assertNotIn('ScopeSidecar', self.text)
        self.assertNotIn('class="brand"', self.text)

    def test_capture_button_is_fixed_bottom_left_and_saves_viewed_image(self):
        start = self.text.index('  .quick-capture {')
        end = self.text.index('  .layout {', start)
        css = self.text[start:end]
        for needle in ('position: fixed', 'left:', 'bottom:',
                       'border-radius: 50%', 'width: 64px', 'height: 64px'):
            self.assertIn(needle, css)
        self.assertIn('id="captureBtn"', self.text)
        self.assertIn('>拍摄<', self.text)
        self.assertIn('>一张<', self.text)
        start = self.text.index('async function captureViewedImage()')
        end = self.text.index('async function catalogSearch()', start)
        block = self.text[start:end]
        self.assertIn("cmd('camera.save_viewed'", block)
        self.assertIn('cameraOpened()', block)
        self.assertIn('state.camera.capturing', block)
        self.assertIn('state.captureBusy', block)
        self.assertLess(block.index('state.captureBusy = true'),
                        block.index("cmd('camera.save_viewed'"))
        self.assertNotIn("cmd('mount.", block)
        self.assertNotIn("cmd('camera.set'", block)

    def test_stretch_labels_use_familiar_names(self):
        for label in ('>黑点<', '>中间调<', '>白点<'):
            self.assertIn(label, self.text)
        for old in ('>黑场<', '>中场<', '>白场<'):
            self.assertNotIn(old, self.text)

    def test_low_frequency_controls_fold_and_annotation_is_primary(self):
        display_start = self.text.index('<details class="card area-display fold-card">')
        display_end = self.text.index('</details>', display_start)
        display = self.text[display_start:display_end]
        self.assertNotIn(' open', display[:200])
        for needle in ('id="blackRange"', 'id="midRange"', 'id="whiteRange"',
                       'id="autoStretch"', 'id="resetStretch"'):
            self.assertIn(needle, display)
        binning_start = self.text.index('<details class="subsection">')
        binning_end = self.text.index('</details>', binning_start)
        binning = self.text[binning_start:binning_end]
        self.assertNotIn(' open', binning[:120])
        self.assertIn('id="binningSelect"', binning)
        self.assertIn('id="binningApply"', binning)
        features = self.text[self.text.index('<section class="card area-features">'):
                             self.text.index('<details class="card diag area-diag">')]
        self.assertIn('<button id="annotateBtn" class="btn primary"', features)
        self.assertLess(features.index('id="annotateBtn"'),
                        features.index('id="solveBtn"'))
        self.assertLess(self.text.index('class="card area-catalog"'),
                        self.text.index('class="card area-features"'))

    def test_status_scrolls_and_stop_is_fixed_circle(self):
        top_start = self.text.index('  .top {')
        top_end = self.text.index('  .pills {', top_start)
        top_css = self.text[top_start:top_end]
        self.assertNotIn('position: sticky', top_css)
        stop_start = self.text.index('  .header-stop {')
        stop_end = self.text.index('  .layout {', stop_start)
        stop_css = self.text[stop_start:stop_end]
        self.assertIn('position: fixed', stop_css)
        self.assertIn('border-radius: 50%', stop_css)
        self.assertIn('width: 64px', stop_css)
        self.assertIn('height: 64px', stop_css)
        self.assertIn('id="headerStop"', self.text)

    def test_commands_are_the_control_set(self):
        for needle in ("camera.get", "cmd('camera.set'", "cmd('display.get'",
                       "cmd('display.set'", "cmd('display.stretch'",
                       "cmd('mount.status'", "mount.jog.rates",
                       "cmd('mount.jog.start'", "cmd('mount.jog.heartbeat'",
                       "cmd('mount.jog.stop'", "cmd('mount.stop'",
                       "cmdRetryRead('catalog.query'",
                       "cmd('annotation.identify.start'",
                       "cmd('annotation.identify.status'",
                       "cmd('sharpcap.annotation.start'",
                       "cmd('sharpcap.annotation.stop'",
                       "cmd('sharpcap.annotation.status'",
                       "cmd('mount.goto'", "cmd('mount.sync'",
                       "cmd('mount.tracking.set'", "cmd('camera.save_viewed'"):
            self.assertIn(needle, self.text)

    def test_catalog_kind_filter_covers_static_sources(self):
        for kind in ('messier', 'deep-sky', 'star'):
            self.assertIn('value="' + kind + '"', self.text)

    def test_mount_motion_has_lease_and_release_safety(self):
        self.assertIn('lease_seconds: 5.0', self.text)
        self.assertIn('setInterval(sendHeartbeat, 750)', self.text)
        self.assertIn("error.code === 'jog_stop_pending'", self.text)
        for event in ('blur', 'pagehide', 'offline'):
            start = self.text.index("window.addEventListener('" + event + "'")
            self.assertIn('stopMotion(false)', self.text[start:start + 320])
        start = self.text.index("document.addEventListener('visibilitychange'")
        self.assertIn('stopMotion(false)', self.text[start:start + 320])
        start = self.text.index('async function startJog(')
        end = self.text.index('async function refreshMountUntilSettled(', start)
        block = self.text[start:end]
        self.assertIn('mount.identity.allowed', block)
        self.assertIn("cmd('mount.jog.stop'", block)

    def test_sliders_and_presets_present(self):
        for needle in ('id="exposureRange"', 'id="gainRange"', 'id="blackRange"',
                       'id="midRange"', 'id="whiteRange"', 'exposurePresets',
                       'gainPresets', 'binningSelect', "cmd('camera.set'"):
            self.assertIn(needle, self.text)

    def test_polling_does_not_read_preview_sessions(self):
        start = self.text.index('function startPolling()')
        end = self.text.index('async function connect()', start)
        block = self.text[start:end]
        self.assertIn("cmdRetryRead('mount.status'", block)
        self.assertIn("cmdRetryRead('camera.get'", block)
        self.assertNotIn('preview', block)
        self.assertNotIn('session', block)

    def test_slider_result_is_synced_to_numeric_input(self):
        # Regression: a focused range slider must update the numeric input;
        # otherwise a later numeric commit reads the previous exposure/gain
        # value and silently reverts SharpCap.
        start = self.text.index("$('exposureRange').addEventListener('input'")
        end = self.text.index("$('exposureInput').addEventListener('keydown'", start)
        block = self.text[start:end]
        self.assertIn("$('exposureInput').value", block)
        self.assertIn("$('exposureRange').addEventListener('change'", block)
        self.assertIn("applyControl('Exposure', value)", block)
        start = self.text.index("$('gainRange').addEventListener('input'")
        end = self.text.index("$('gainInput').addEventListener('keydown'", start)
        block = self.text[start:end]
        self.assertIn("$('gainInput').value", block)
        self.assertIn("$('gainRange').addEventListener('change'", block)
        self.assertIn("applyControl('Gain', value)", block)
        exposure = self.text[self.text.index('function renderExposure('):
                              self.text.index('function renderGain(')]
        gain = self.text[self.text.index('function renderGain('):
                         self.text.index('function renderBinning(')]
        for block in (exposure, gain):
            self.assertIn('document.activeElement !== input', block)
            self.assertIn('document.activeElement !== range', block)
            self.assertIn('Number(control.value).toFixed(6)', block)

    def test_sliders_and_numeric_fields_apply_without_confirm_button(self):
        # Mobile UI: the slider applies on release; no separate Apply click.
        self.assertNotIn('id="exposureApply"', self.text)
        self.assertNotIn('id="gainApply"', self.text)
        self.assertNotIn('应用曝光', self.text)
        self.assertNotIn('应用增益', self.text)
        self.assertIn("function applyExposureInput()", self.text)
        self.assertIn("function applyGainInput()", self.text)
        self.assertIn("$('exposureInput').addEventListener('change', applyExposureInput)", self.text)
        self.assertIn("$('gainInput').addEventListener('change', applyGainInput)", self.text)
        self.assertIn("$('exposureInput').addEventListener('keydown'", self.text)
        self.assertIn("$('gainInput').addEventListener('keydown'", self.text)

    def test_sync_confirms_but_goto_requires_tracking_without_dialog(self):
        start = self.text.index("cmd('mount.sync'")
        before = self.text[max(0, start - 1200):start]
        self.assertIn('window.confirm', before)
        start = self.text.index('async function gotoSelectedTarget()')
        end = self.text.index('function pollGoto(', start)
        block = self.text[start:end]
        self.assertNotIn('window.confirm', block)
        self.assertIn("请先开启 Tracking 再 GoTo", block)
        self.assertIn('mountState.tracking', block)
        self.assertLess(block.index('mountState.tracking'),
                        block.index("cmd('mount.goto'"))

    def test_tracking_control_is_explicit_and_confirmed(self):
        self.assertNotIn('SetTracking', self.text)
        self.assertEqual(self.text.count("cmd('mount.tracking.set'"), 1)
        start = self.text.index('async function toggleTracking()')
        end = self.text.index('async function stopJog()', start)
        block = self.text[start:end]
        self.assertIn('window.confirm', block)
        self.assertLess(block.index('window.confirm'),
                        block.index("cmd('mount.tracking.set'"))
        self.assertIn('m.can_set_tracking', block)
        self.assertIn('m.slewing', block)
        self.assertIn('state.jog', block)
        render = self.text[self.text.index('function renderTrackingButton('):
                           self.text.index('function renderMount(')]
        self.assertIn('m.can_set_tracking', render)
        self.assertIn('state.trackingBusy', render)

    def test_annotation_refreshes_solve_before_native_trigger(self):
        start = self.text.index('async function annotate()')
        end = self.text.index('function pollAnnotation()', start)
        block = self.text[start:end]
        self.assertIn('await runSolve()', block)
        self.assertLess(block.index('await runSolve()'),
                        block.index("cmd('sharpcap.annotation.start'"))

    def test_annotation_button_toggles_the_native_window_closed(self):
        start = self.text.index('async function annotate()')
        end = self.text.index('function pollAnnotation()', start)
        block = self.text[start:end]
        self.assertIn('state.sharpcap.active === true', block)
        self.assertIn("cmd('sharpcap.annotation.stop'", block)
        toggle = block.index('state.sharpcap.active === true')
        solve = block.index('await runSolve()')
        self.assertLess(toggle, solve)
        self.assertNotIn('await runSolve()', block[toggle:block.index('const solved = await runSolve()')])

    def test_emergency_stop_is_not_queued_behind_jog_refresh(self):
        start = self.text.index('async function stopMotion(')
        end = self.text.index('async function pollJog(', start)
        block = self.text[start:end]
        self.assertLess(block.index("cmd('mount.stop'"), block.index('stopJog()'))

    def test_goto_retries_transient_mount_busy(self):
        start = self.text.index('async function gotoSelectedTarget()')
        end = self.text.index('function pollGoto(', start)
        block = self.text[start:end]
        self.assertIn("error.code === 'busy'", block)
        self.assertIn('await sleep(', block)

    def test_solve_and_sync_uses_the_solve_result_and_mount_sync(self):
        self.assertIn('async function solveAndSync()', self.text)
        start = self.text.index('async function solveAndSync()')
        end = self.text.index('async function annotate()', start)
        block = self.text[start:end]
        self.assertIn('await runSolve()', block)
        self.assertIn('pos.right_ascension_raw', block)
        self.assertIn('pos.declination_raw', block)
        self.assertIn("cmd('mount.sync'", block)

    def test_field_ui_keeps_explanatory_copy_out_of_primary_view(self):
        for old_notice in ('大按钮与滑块控制', '按住移动，松开即停',
                           '拉伸只作用于 SharpCap 显示',
                           'Binning 可能保留 SharpCap',
                           '先点击星表结果，再 GoTo',
                           '深空标注会在 SharpCap 画面显示星表目标',
                           '解析调用 SharpCap 当前画面',
                           '诊断（默认折叠）', '输入名称查询'):
            self.assertNotIn(old_notice, self.text)
        self.assertIn('.notice:empty, .results:empty { display: none; }', self.text)
        self.assertIn('无图控制 · 实时画面在 SharpCap · 不传输图像', self.text)
        for dynamic_hint in ('请先开启 Tracking 再 GoTo',
                             '指向偏差过大，请先解析并同步',
                             '正在采集：参数可能被拒绝'):
            self.assertIn(dynamic_hint, self.text)

    def test_page_states_it_transfers_no_images(self):
        self.assertIn('不传输图像', self.text)
        self.assertIn('实时画面在 SharpCap', self.text)

    def test_accepts_six_digit_short_code_or_full_token(self):
        self.assertIn('6 位数字短码或完整 token', self.text)
        self.assertIn(r'/^\d{6}$/.test(value)', self.text)
        self.assertIn('value.length < 16', self.text)


if __name__ == '__main__':
    unittest.main()
