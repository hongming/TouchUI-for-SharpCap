"""Static contract checks for the /control page and optional live preview.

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

    def test_page_forbids_internal_preview_and_canvas(self):
        for needle in ('/api/preview', "'preview.", 'camera.mode',
                       'annotation.overlay', 'annotation.calibrate',
                       'solve.', '<canvas', 'mjpeg'):
            self.assertNotIn(needle, self.text)
        for needle in ('/api/live/frame', '<img id="livePreviewImage"',
                       "cmd('live_preview.start'", "cmd('live_preview.stop'"):
            self.assertIn(needle, self.text)

    def test_token_is_memory_only(self):
        self.assertIn("token: ''", self.text)
        self.assertNotIn('sessionStorage', self.text)
        self.assertNotIn('document.cookie', self.text)
        storage_lines = [line for line in self.text.splitlines() if 'localStorage' in line]
        self.assertTrue(storage_lines)
        for line in storage_lines:
            self.assertNotIn('token', line.lower())

    def test_page_uses_single_column_layout_and_theme_toggle(self):
        self.assertIn('id="themeBtn"', self.text)
        self.assertIn('data-theme="light"', self.text)
        self.assertIn('--content-width: 760px;', self.text)
        self.assertIn('grid-template-columns: minmax(0, 1fr);', self.text)
        self.assertIn('max-width: var(--content-width);', self.text)
        self.assertIn('justify-content: center', self.text)
        self.assertNotIn('ScopeSidecar', self.text)
        self.assertNotIn('class="brand"', self.text)

    def test_capture_button_lives_in_sticky_header_and_saves_viewed_image(self):
        header_start = self.text.index('<header class="top">')
        header_end = self.text.index('</header>', header_start)
        header = self.text[header_start:header_end]
        self.assertEqual(header.count('id="captureBtn"'), 1)
        self.assertEqual(header.count('id="headerStop"'), 1)
        self.assertLess(header.index('id="captureBtn"'), header.index('id="connPill"'))
        self.assertLess(header.index('id="mountPill"'), header.index('id="headerStop"'))
        self.assertIn('id="captureText1"', header)
        self.assertIn('id="captureText2"', header)
        self.assertIn('>保存画面<', header)
        self.assertIn('>含显示拉伸<', header)
        self.assertIn('>停底座<', header)
        self.assertIn('aria-label="停止底座移动和 GoTo"', header)
        self.assertIn('title="停止底座移动 / GoTo"', header)
        self.assertNotIn('quick-capture', self.text)
        self.assertNotIn('header-stop', self.text)
        top_start = self.text.index('  .top {')
        top_end = self.text.index('  .top-status {', top_start)
        top_css = self.text[top_start:top_end]
        self.assertIn('position: sticky', top_css)
        self.assertIn('top: 0', top_css)
        self.assertIn('z-index: 30', top_css)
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
        binning_start = self.text.index('<details class="card area-binning fold-card">')
        binning_end = self.text.index('</details>', binning_start)
        binning = self.text[binning_start:binning_end]
        self.assertNotIn(' open', binning[:120])
        self.assertIn('id="binningSelect"', binning)
        self.assertIn('id="binningApply"', binning)
        features_start = self.text.index(
            '<details class="card area-features fold-card" id="sharpcapCard">')
        features_end = self.text.index('</details>', features_start) + len('</details>')
        features = self.text[features_start:features_end]
        self.assertNotIn(' open', features[:180])
        self.assertIn('id="sharpcapSummary"', features)
        self.assertIn('<button id="annotateBtn" class="btn primary"', features)
        self.assertLess(features.index('id="annotateBtn"'),
                        features.index('id="solveBtn"'))
        self.assertLess(self.text.index('class="card area-catalog"'), features_start)
        self.assertLess(features_start, self.text.index('<details class="card diag area-diag">'))

    def test_sticky_header_keeps_capture_and_stop_visible(self):
        top_start = self.text.index('  .top {')
        top_end = self.text.index('  .top-status {', top_start)
        top_css = self.text[top_start:top_end]
        self.assertIn('position: sticky', top_css)
        self.assertIn('top: 0;', top_css)
        self.assertIn('z-index: 30;', top_css)
        self.assertIn('grid-template-columns: auto minmax(0, 1fr) auto', top_css)
        self.assertNotIn('position: fixed', top_css)
        header_start = self.text.index('<header class="top">')
        header_end = self.text.index('</header>', header_start)
        header = self.text[header_start:header_end]
        self.assertLess(header.index('id="captureBtn"'),
                        header.index('id="headerStop"'))
        self.assertLess(header.index('id="themeBtn"'),
                        header.index('id="headerStop"'))
        stop_pos = header.index('id="headerStop"')
        self.assertGreater(stop_pos, header.index('id="cameraPill"'))
        self.assertGreater(stop_pos, header.index('id="mountPill"'))
        self.assertIn('class="top-action stop-btn"', header)
        self.assertNotIn('border-radius: 50%', self.text[:self.text.index('  .login {')])
        self.assertIn('id="jogStop"', self.text)
        self.assertLess(header.index('id="captureBtn"'),
                        header.index('id="headerStop"'))

    def test_commands_are_the_control_set(self):
        for needle in ("camera.get", "cmd('camera.set'", "cmd('display.get'",
                       "cmd('display.set'", "cmd('display.stretch'",
                       "cmd('display.zoom.set'", "'camera.format.set'",
                       "'camera.output_format.set'",
                       "cmd('camera.list'", "cmd('camera.select'",
                       "cmd('mount.status'",
                       "mount.jog.rates",
                       "cmd('mount.jog.start'", "cmd('mount.jog.heartbeat'",
                       "cmd('mount.jog.stop'", "cmd('mount.stop'",
                       "cmdRetryRead('catalog.query'",
                       "kinds: ['solar-system']",
                       "cmd('annotation.identify.start'",
                       "cmd('annotation.identify.status'",
                       "cmd('sharpcap.annotation.start'",
                       "cmd('sharpcap.annotation.stop'",
                       "cmd('sharpcap.annotation.status'",
                       "cmdRetryRead('sharpcap.reticule.status'",
                       "cmd('sharpcap.reticule.set'",
                       "cmd('mount.goto'", "cmd('mount.sync'",
                       "cmd('mount.tracking.set'", "cmd('camera.save_viewed'",
                       "cmdRetryRead('camera.capture.status'", "cmd('camera.capture.still'",
                       "cmd('camera.capture.cancel'", "cmd('camera.recording.start'",
                       "cmd('camera.recording.stop'",
                       "cmdRetryRead('scope.status'", "cmd('scope.target_name.set'",
                       "cmd('scope.night_mode.set'", "cmd('scope.keep_awake.set'",
                       "cmd('scope.live_view.restore'",
                       "cmdRetryRead('camera.thermal.status'", "cmd('camera.thermal.set'",
                       "cmd('live_preview.start'", "cmd('live_preview.stop'"):
            self.assertIn(needle, self.text)

    def test_catalog_kind_filter_covers_static_and_solar_sources(self):
        for kind in ('messier', 'deep-sky', 'star', 'solar-system'):
            self.assertIn('value="' + kind + '"', self.text)
        self.assertIn('恒星（HR）', self.text)
        self.assertNotIn('Hipparcos', self.text)

    def test_direct_messier_and_solar_lists_gate_selection_by_altitude(self):
        for needle in ('DIRECT_LIST_KINDS', 'function isDirectListKind(',
                       'function syncCatalogKindUi()', 'with_altitude: true',
                       "limit: 200, kinds: ['messier']",
                       "q: '', limit: 100, kinds: ['solar-system']",
                       "limit: 20000, kinds: [kind], with_altitude: true",
                       'function catalogTargetName(',
                       'function targetAltitudeBlocked(',
                       'above_min_altitude !== true', 'button.disabled = true',
                       'id="catalogVisibility"', '目标低于高度角阈值，不能选中',
                       '低于 {min}° 的目标不可选', 'results.direct-list',
                       'const CATALOG_PAGE_SIZE = 8',
                       'const pageSize = CATALOG_PAGE_SIZE'):
            self.assertIn(needle, self.text)
        self.assertNotIn('Math.max(8, targets.length)', self.text)
        self.assertNotIn('.results.direct-list { max-height: 360px; overflow-y: auto;', self.text)
        query = self.text[self.text.index('async function queryCatalogSearch('):
                          self.text.index('async function catalogSearch()')]
        self.assertIn("{limit: 200, kinds: ['messier'], with_altitude: true}",
                      query.replace(' ', ' '))
        self.assertIn("{q: '', limit: 100, kinds: ['solar-system'], with_altitude: true}",
                      query.replace(' ', ' '))
        self.assertIn("{q: '', limit: 20000, kinds: [kind], with_altitude: true}",
                      query.replace(' ', ' '))
        self.assertIn("['messier', 'deep-sky', 'star', 'solar-system']", self.text)
        # Direct kinds load automatically on kind change without search input.
        start = self.text.index("$('catalogKind').addEventListener('change'")
        end = self.text.index("$('catalogMore').addEventListener", start)
        block = self.text[start:end]
        self.assertIn('syncCatalogKindUi()', block)
        self.assertLess(block.index('syncCatalogKindUi()'),
                        block.index("if (isDirectListKind($('catalogKind').value)) catalogSearch()"))
        # Blocked targets cannot be selected even if a click is synthesized.
        select = self.text[self.text.index('function selectTarget(target)'):
                           self.text.index('async function gotoSelectedTarget()')]
        self.assertIn('if (target && targetAltitudeBlocked(target))', select)
        self.assertLess(select.index('targetAltitudeBlocked(target)'),
                        select.index('state.selectedTarget = target || null'))
        # Static target search without altitude remains available for other kinds.
        search = self.text[self.text.index('async function catalogSearch()'):
                           self.text.index('function appendCatalogResults()')]
        self.assertIn('if (!direct && !q) return;', search)
        self.assertIn('const result = await queryCatalogSearch(q, kind);', search)

    def test_dynamic_solar_target_refreshes_coordinates_before_mount_goto(self):
        self.assertIn('async function queryCatalogSearch(', self.text)
        self.assertIn("kinds: ['solar-system']", self.text)
        start = self.text.index('async function gotoSelectedTarget()')
        end = self.text.index('function pollGoto(', start)
        block = self.text[start:end]
        self.assertIn("cmdRetryRead('catalog.query', {id: target.id, kinds: ['solar-system'], limit: 1}, 2)", block)
        self.assertIn('dynamic_refresh_failed', block)
        self.assertIn('目标已不可用', block)
        self.assertLess(block.index("cmdRetryRead('catalog.query'"),
                        block.index("cmd('mount.goto'"))
        self.assertIn('position_time_utc', block)
        self.assertIn('summaryTargetText(target)', block)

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

    def test_camera_picker_is_explicit_and_guarded(self):
        for needle in ('id="cameraPicker"', 'id="cameraList"',
                       'id="cameraListRead"', 'id="cameraListRefresh"',
                       '摄像头选择', '切换前请先停止实时预览、解析、标注、拍摄和底座运动。',
                       '刷新列表'):
            self.assertIn(needle, self.text)
        start = self.text.index('async function selectCamera(')
        end = self.text.index('function stillFormatKind(', start)
        block = self.text[start:end]
        self.assertIn("cmd('camera.select'", block)
        self.assertIn('state.cameraSelectBusy', block)
        self.assertNotIn("cmd('mount.", block)
        self.assertNotIn("cmd('camera.set'", block)
        poll = self.text[self.text.index('function startPolling()'):
                         self.text.index('async function enterWithCredential(')]
        self.assertIn("cmdRetryRead('camera.list'", poll)
        self.assertIn('!state.cameraSelectBusy', poll)

    def test_mount_and_focuser_connection_controls_are_absent(self):
        for removed in ('id="mountConnection"', 'id="mountConnectionRead"',
                        'id="mountConnectionNote"', 'id="mountConnectionApply"',
                        'mount.connection.set', 'mountConnectionBusy',
                        'mountConnectedState', 'mountConnectionTarget',
                        'renderMountConnection', 'waitForMountConnection',
                        'changeMountConnection', '>连接底座<', '>断开底座<',
                        '底座连接', 'focuser.connection', 'focuser.connect',
                        'focuser.disconnect', '连接调焦器', '断开调焦器'):
            self.assertNotIn(removed, self.text, removed)
        for removed in ('id="mountList"', 'id="mountListRefresh"',
                        'mount.list', '刷新底座列表', '底座列表不可用',
                        '未发现底座', '底座列表读取失败'):
            self.assertNotIn(removed, self.text, removed)
        # Both devices are selected and connected by SharpCap; TouchUI only
        # reads status and sends motion/tracking actions for the selected mount
        # and explicit move/stop for the selected focuser.
        for needle in ("cmdRetryRead('mount.status'", "cmdRetryRead('focuser.status'",
                       "cmd('focuser.move'", "cmd('focuser.stop'",
                       "cmd('mount.tracking.set'", "cmd('mount.goto'"):
            self.assertIn(needle, self.text)
        self.assertNotIn('mount.connection', self.text)
        self.assertNotIn('focuser.connection', self.text)
        poll = self.text[self.text.index('function startPolling()'):
                         self.text.index('async function enterWithCredential(')]
        self.assertIn("cmdRetryRead('mount.status'", poll)
        self.assertIn("cmdRetryRead('focuser.status'", poll)
        self.assertNotIn('mount.list', poll)
        self.assertNotIn('mountList', poll)
        self.assertNotIn('refreshMountList', self.text)
        self.assertNotIn('renderMountList', self.text)

    def test_p1_fold_defaults_and_active_task_bar(self):
        fold_start = self.text.index(
            '<details class="camera-picker target-name-fold" id="targetNameFold">')
        fold_end = self.text.index('</details>', fold_start) + len('</details>')
        fold = self.text[fold_start:fold_end]
        self.assertNotIn(' open', fold[:180])
        for needle in ('id="targetNameRead"', 'id="targetNameInput"',
                       'id="targetNameApply"', 'id="targetNameUseSelected"',
                       'id="targetNameNote"', 'SharpCap 目标名称'):
            self.assertIn(needle, fold)
        target_card_start = self.text.index('<section class="card area-catalog">')
        target_card_end = self.text.index('</section>', target_card_start)
        target_card = self.text[target_card_start:target_card_end]
        self.assertIn('id="targetNameFold"', target_card)

        capture_start = self.text.index('<details class="card area-capture fold-card" id="captureCard">')
        capture_end = self.text.index('</details>', capture_start)
        capture = self.text[capture_start:capture_end]
        self.assertNotIn(' open', capture[:200])
        self.assertIn('id="captureSummary"', capture)
        features_start = self.text.index('<details class="card area-features fold-card" id="sharpcapCard">')
        features_end = self.text.index('</details>', features_start)
        features = self.text[features_start:features_end]
        self.assertNotIn(' open', features[:200])
        self.assertIn('id="sharpcapSummary"', features)

        header_start = self.text.index('<header class="top">')
        header_end = self.text.index('</header>', header_start)
        header = self.text[header_start:header_end]
        self.assertIn('id="activeTasks"', header)
        self.assertIn('role="region" aria-label="活跃任务" hidden', header)
        for needle in ('id="activeRecordTask"', 'id="activeRecordText"',
                       'id="activeRecordStop"', 'id="activeStillTask"',
                       'id="activeStillText"', 'id="activeStillCancel"',
                       'id="activeStackTask"', 'id="activeStackText"',
                       'id="activeStackToggle"', 'id="activeStackSave"',
                       'id="activePreviewTask"', 'id="activePreviewText"',
                       'id="activePreviewStop"'):
            self.assertIn(needle, header)
        self.assertIn('停止录制', header)
        self.assertIn('暂停叠加', header)
        self.assertIn('保存叠加', header)
        self.assertIn('停止预览', header)
        self.assertIn('.active-tasks {', self.text)
        self.assertIn('.active-task {', self.text)
        self.assertIn('function renderActiveTasks()', self.text)
        self.assertIn('function captureSummaryText(parts)', self.text)
        self.assertIn('function syncHeaderScrollOffset()', self.text)
        self.assertIn('ResizeObserver', self.text)
        for binding in ("$('activeRecordStop').addEventListener('click', () => { stopNativeRecording(); })",
                        "$('activeStillCancel').addEventListener('click', () => { cancelRawStill(); })",
                        "$('activeStackToggle').addEventListener('click', () => {",
                        "$('activeStackSave').addEventListener('click', () => { saveLiveStack('stack'); })",
                        "$('activePreviewStop').addEventListener('click', () => { stopLivePreview(true); })"):
            self.assertIn(binding, self.text)
        self.assertIn("t('录制中 · 帧数 {frames}', {frames: frames})", self.text)
        self.assertIn("t('实时预览') + ' · '", self.text)
        self.assertIn("t('实时叠加') + ' · '", self.text)
        self.assertIn("summaryEl.textContent = t('深空标注不可用')", self.text)
        self.assertIn('top-status', self.text)
        self.assertIn('.pill { font-size: 11.5px; padding: 4px 8px; }', self.text)

    def test_p2_demo_columns_camera_notice_and_catalog_paging(self):
        # Explicit wide-screen demo multi-column mode: off by default, never width-driven.
        row_start = self.text.index('<label class="display-toggle" id="demoColumnsRow">')
        row_end = self.text.index('</label>', row_start) + len('</label>')
        row = self.text[row_start:row_end]
        self.assertIn('id="demoColumnsToggle"', row)
        self.assertIn('type="checkbox"', row)
        self.assertNotIn(' checked', row)
        self.assertIn('宽屏多列（演示）', row)
        self.assertIn('仅宽屏（≥1024px）可用；显式开启后以三列展示，默认关闭，不会按窗口宽度自动开启', row)
        for needle in ('@media (min-width: 1024px)',
                       ':root[data-demo-columns="true"] { --content-width: 1440px; }',
                       ':root[data-demo-columns="true"] .layout',
                       'column-count: 3;',
                       'break-inside: avoid;',
                       'WIDE_DEMO_QUERY = \'(min-width: 1024px)\'',
                       'const displaySettings = { contrast: false, compact: false, demoColumns: false, previewRedFilter: false, brightness: 100 };',
                       'displaySettings.demoColumns = true',
                       "root.setAttribute('data-demo-columns',",
                       'demoColumns: displaySettings.demoColumns',
                       "$('demoColumnsToggle').addEventListener('change'",
                       'window.addEventListener(\'resize\', applyDisplaySettings)'):
            self.assertIn(needle, self.text)
        self.assertIn("if (prefs && prefs.demoColumns === true) document.documentElement.setAttribute('data-demo-columns', 'true')",
                      self.text)
        self.assertIn("if (prefs && prefs.previewRedFilter === true) document.documentElement.setAttribute('data-preview-red', 'true')",
                      self.text)
        self.assertIn("root.setAttribute('data-preview-red', displaySettings.previewRedFilter ? 'true' : 'false')",
                      self.text)

        # Mount card camera dependency notice sits above the mount controls.
        mount_start = self.text.index('<section class="card area-mount">')
        mount_end = self.text.index('</section>', mount_start)
        mount = self.text[mount_start:mount_end]
        self.assertLess(mount.index('id="mountCameraNotice"'), mount.index('class="mount-head"'))
        self.assertIn('id="mountCameraNotice" class="notice warn-text mount-camera-notice" hidden', mount)
        for needle in ('function syncMountCameraNotice()',
                       'const show = Boolean(state.connected && !cameraOpened());',
                       "t('相机未连接，底座控制不可用；请先在 SharpCap 中连接相机')",
                       '    syncMountCameraNotice();'):
            self.assertIn(needle, self.text)

        # Catalog results use page-by-page expansion instead of a nested 360px scroller.
        self.assertNotIn('.results.direct-list { max-height: 360px; overflow-y: auto; padding-right: 4px; }', self.text)
        self.assertIn('const CATALOG_PAGE_SIZE = 8;', self.text)
        self.assertIn('const pageSize = CATALOG_PAGE_SIZE;', self.text)

        # Stale mount jog rates are retried once polling sees a ready/allowed mount
        # and refreshed when SharpCap reports a different mount identity.
        for needle in ('function currentMountRatesKey()',
                       'function ensureMountRates(snapshot)',
                       "if (state.rates.length && state.ratesKey === key) return;",
                       "if (state.ratesAttemptKey === key && now - state.ratesAttemptAt < 5000) return;",
                       "if (applyMountStatus(mount, mountMeta)) ensureMountRates(mount);",
                       "cmdRetryRead('mount.jog.rates', {}, 1).then((result) => {",
                       "state.ratesKey = (values.rates.available && state.rates.length) ? currentMountRatesKey() : '';"):
            self.assertIn(needle, self.text)

    def test_bit_depth_output_format_and_zoom_controls_are_explicit(self):
        for needle in ('id="formatCard"', 'id="colourSpaceSelect"',
                       'id="colourSpaceApply"', 'id="outputFormatSelect"',
                       'id="outputFormatApply"', '位深与保存格式',
                       'id="zoomRange"', 'id="zoomAuto"', 'id="zoomReset"',
                       'SharpCap 缩放', '自动适应'):
            self.assertIn(needle, self.text)
        format_start = self.text.index('id="formatCard"')
        format_end = self.text.index('</details>', format_start)
        block = self.text[format_start:format_end]
        self.assertIn('id="colourSpaceSelect"', block)
        self.assertIn('id="outputFormatSelect"', block)
        self.assertIn('function captureFormatInfo(value)', self.text)
        self.assertIn("return {raw: raw, kind: 'video', format: 'AVI'}", self.text)
        self.assertIn("return {raw: raw, kind: 'video', format: 'SER'}", self.text)
        self.assertIn('outputChoices = advertised.filter((value) => Boolean(captureFormatInfo(value).kind))',
                      self.text)

    def test_real_capture_and_recording_controls_are_explicit_and_guarded(self):
        for needle in ('id="captureCard"', 'id="captureFormatNote"',
                       'id="stillStateRead"', 'id="stillCaptureBtn"',
                       'id="stillCancelBtn"', 'id="stillInfo"',
                       'id="recordStateRead"', 'id="recordDuration"',
                       'id="recordStartBtn"', 'id="recordStopBtn"',
                       'id="recordInfo"', '真实拍摄与录制', '真实单帧',
                       '视频录制', '最长时长（秒）'):
            self.assertIn(needle, self.text)
        card_start = self.text.index('<details class="card area-capture fold-card" id="captureCard">')
        card_end = self.text.index('</details>', card_start) + len('</details>')
        card = self.text[card_start:card_end]
        self.assertNotIn(' open', card[:200])
        self.assertIn('id="captureSummary"', card)
        self.assertIn('id="recordDuration"', card)
        self.assertIn('min="1" max="3600"', card)
        self.assertIn('原始拍摄', card)
        self.assertIn('开始录制', card)
        self.assertIn('停止录制', card)
        self.assertIn('id="stillDisabledReason"', card)
        self.assertIn('id="recordDisabledReason"', card)
        self.assertIn('点“原始拍摄”或“保存画面”时会按需切换到 PNG/FITS，点“开始录制”时会按需切换到 AVI/SER。', card)
        capture_fn = self.text[self.text.index('async function captureViewedImage()'):
                               self.text.index('const LIVE_PREVIEW_TARGET_INTERVAL_MS', self.text.index('async function captureViewedImage()'))]
        self.assertIn("ensureCaptureFormat('still')", capture_fn)
        self.assertIn('captureJobActive()', capture_fn)
        self.assertIn("cmd('camera.save_viewed'", capture_fn)
        self.assertNotIn("captureFormat.kind === 'video'", capture_fn)
        self.assertIn('function ensureCaptureFormat(kind)', self.text)
        self.assertIn("cmd('camera.output_format.set', {value: value})", self.text)
        self.assertIn("hasCaptureFormatKind('still')", self.text)
        self.assertIn("hasCaptureFormatKind('video')", self.text)
        self.assertIn("preferredCaptureFormat(kind)", self.text)
        self.assertIn("['SER', 'AVI']", self.text)
        self.assertIn("['PNG', 'FITS']", self.text)
        actions = self.text[self.text.index('async function captureRawStill()'):
                            self.text.index('async function applyZoom(', self.text.index('async function captureRawStill()'))]
        for forbidden in ("cmd('mount.", "cmd('camera.set'", "mount.tracking.set",
                          'mount.goto', 'mount.sync', 'mount.connection.set'):
            self.assertNotIn(forbidden, actions, forbidden)
        self.assertIn("cmd('camera.capture.still', {}, 45000)", actions)
        self.assertIn("cmd('camera.capture.cancel', {capture_id: still.capture_id}, 20000)", actions)
        self.assertIn("cmd('camera.recording.start', {duration_seconds: seconds}, 45000)", actions)
        self.assertIn("cmd('camera.recording.stop', {}, 45000)", actions)
        self.assertIn("const STILL_STATE_KEYS", self.text)
        self.assertIn("const RECORDING_STATE_KEYS", self.text)
        self.assertIn('parts.recordingActive || parts.nativeCapturing', self.text)
        self.assertIn('applyMountStatus(mount, mountMeta)', self.text)
        self.assertGreaterEqual(self.text.count("camera.capture.status"), 2)
        self.assertIn('renderCaptureStatus(captureResult.value)', self.text)
        self.assertIn("state.captureStatus = null", self.text)

    def test_thermal_and_sharpcap_shortcut_controls_are_explicit_and_guarded(self):
        for needle in ('id="thermalCard"', 'id="thermalSummary"', 'id="thermalTempRead"',
                       'id="thermalCoolerRead"', 'id="thermalPowerRead"',
                       'id="thermalTargetInput"', 'id="thermalTargetApply"',
                       'id="thermalCoolerBtn"', 'id="thermalNote"',
                       'id="nativeCard"', 'id="nativeSummary"', 'id="nightModeRead"',
                       'id="nightModeBtn"', 'id="keepAwakeRead"', 'id="keepAwakeBtn"',
                       'id="nativeLiveViewRead"', 'id="nativeLiveViewBtn"',
                       'id="nativeNote"', 'id="targetNameRead"', 'id="targetNameInput"',
                       'id="targetNameApply"', 'id="targetNameUseSelected"',
                       'id="targetNameNote"', '温度与制冷', 'SharpCap 原生快捷项',
                       'SharpCap 目标名称', '目标温度', '传感器温度', '制冷器',
                       '制冷功率', 'SharpCap 夜视模式', '保持电脑唤醒',
                       'SharpCap 原生实时画面', '恢复实时画面', '使用所选目标'):
            self.assertIn(needle, self.text)
        thermal_card = self.text[self.text.index('id="thermalCard"'):
                                 self.text.index('</details>', self.text.index('id="thermalCard"'))]
        self.assertIn('开启制冷', thermal_card)
        self.assertIn('不会强行', self.text)
        self.assertIn('不支持制冷', self.text)
        native_card = self.text[self.text.index('id="nativeCard"'):
                                self.text.index('</details>', self.text.index('id="nativeCard"'))]
        self.assertIn('nightModeBtn', native_card)
        self.assertIn('keepAwakeBtn', native_card)
        self.assertIn('nativeLiveViewBtn', native_card)
        target_card = self.text[self.text.index('<section class="card area-catalog">'):
                                self.text.index('</section>', self.text.index('<section class="card area-catalog">'))]
        self.assertIn('id="targetNameInput"', target_card)
        self.assertIn('id="targetNameUseSelected"', target_card)
        start = self.text.index('function syncScopeControls()')
        end = self.text.index('async function applyZoom(', start)
        block = self.text[start:end]
        for needle in ("cmd('scope.target_name.set'", "cmd('scope.night_mode.set'",
                       "cmd('scope.keep_awake.set'", "cmd('scope.live_view.restore'",
                       "cmd('camera.thermal.set'", 'target_temperature: value',
                       'cooler_on: next', 'targetNameProblem', 'scope.live_view.restore',
                       'cooling_supported', 'target_temperature_controllable',
                       'cooler_on_controllable', '不会强行开启或关闭制冷。',
                       '当前相机不支持制冷；只读取温度，不会发送制冷指令。'):
            self.assertIn(needle, block)
        for forbidden in ("cmd('mount.", "cmd('camera.set'", "mount.tracking.set",
                          'mount.goto', 'mount.sync', 'mount.connection.set'):
            self.assertNotIn(forbidden, block, forbidden)
        actions = self.text[self.text.index('async function applyTargetName('):
                            self.text.index('async function applyZoom(', self.text.index('async function applyTargetName('))]
        for needle in ("cmd('scope.target_name.set'", "cmd('scope.night_mode.set'",
                       "cmd('scope.keep_awake.set'", "cmd('scope.live_view.restore'",
                       "cmd('camera.thermal.set'", 'state.thermalBusy',
                       'state.targetNameBusy', 'state.liveViewBusy'):
            self.assertIn(needle, actions)
        for forbidden in ("cmd('mount.", "cmd('camera.set'", 'mount.tracking.set',
                          'mount.goto', 'mount.sync', 'mount.connection.set'):
            self.assertNotIn(forbidden, actions, forbidden)
        self.assertIn('state.scopeStatus = null', self.text)
        self.assertIn('state.thermalStatus = null', self.text)
        self.assertIn('renderScope(null)', self.text)
        self.assertIn('renderThermal(null)', self.text)
        poll = self.text[self.text.index('function startPolling()'):
                         self.text.index('async function enterWithCredential(')]
        self.assertIn("cmdRetryRead('scope.status'", poll)
        self.assertIn("cmdRetryRead('camera.thermal.status'", poll)
        self.assertNotIn('preview', poll)
        self.assertNotIn('session', poll)

    def test_electric_focuser_footer_is_folded_and_capability_gated(self):
        for needle in ('id="focuserCard"', 'id="focuserSummary"', 'id="focuserNameRead"',
                       'id="focuserPositionRead"', 'id="focuserTempRead"',
                       'id="focuserStepInput"', 'id="focuserStepRead"',
                       'id="focuserMinusBtn"', 'id="focuserPlusBtn"',
                       'id="focuserTargetInput"', 'id="focuserMoveBtn"',
                       'id="focuserStopBtn"', 'id="focuserRangeRead"',
                       'id="focuserNote"', '电动调焦', '调焦器', '当前位置',
                       '调焦器温度', '步进', '目标位置', '移动', '停止调焦',
                       '− 步进', '＋ 步进'):
            self.assertIn(needle, self.text)
        footer_start = self.text.index('<footer class="focuser-footer">')
        footer_end = self.text.index('</footer>', footer_start)
        footer = self.text[footer_start:footer_end + len('</footer>')]
        card_start = footer.index('id="focuserCard"')
        self.assertNotIn(' open', footer[footer.rfind('<details', 0, card_start):
                                       footer.index('>', card_start) + 1])
        self.assertLess(self.text.index('</main>'), footer_start)
        self.assertIn('.focuser-footer {', self.text)
        self.assertIn('.focuser-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }', self.text)
        self.assertIn('.focuser-grid { grid-template-columns: 1fr; }', self.text)
        self.assertIn("'focuser', cmdRetryRead('focuser.status', {}, 1)", self.text)
        self.assertIn('state.focuserStatus = null', self.text)
        self.assertIn('renderFocuser(null)', self.text)
        poll = self.text[self.text.index('function startPolling()'):
                         self.text.index('async function enterWithCredential(')]
        self.assertIn("cmdRetryRead('focuser.status'", poll)
        self.assertIn('renderFocuser(focuser.value)', poll)
        self.assertNotIn('preview', poll)
        self.assertNotIn('session', poll)
        sync = self.text[self.text.index('function focuserErrorMessage('):
                         self.text.index('async function applyTargetName(')]
        for needle in ('status.can_move', 'status.can_stop', 'status.connected === true',
                       'status.move_unconfirmed', 'status.move_reason',
                       '本页不提供选择、连接或断开）。', '本页不提供连接或断开）。',
                       '当前调焦器不支持绝对位置移动。',
                       '当前驱动未提供停止接口；移动中无法从本页停止。',
                       '拍摄、录制、解析、标注或底座移动期间会被拒绝'):
            self.assertIn(needle, sync)
        actions = self.text[self.text.index('async function moveFocuserTo('):
                            self.text.index('async function captureRawStill(', self.text.index('async function moveFocuserTo('))]
        for needle in ("cmd('focuser.move', {position: targetPosition}, 45000)",
                       "cmd('focuser.stop', {}, 20000)", 'state.focuserBusy',
                       'state.focuserStopBusy', 'captureJobActive()', 'state.solveJob',
                       'mountMotionActive()', 'Number.isInteger(targetPosition)',
                       'result.confirmed === true', '等待读回确认'):
            self.assertIn(needle, actions)
        for forbidden in ("cmd('mount.", "cmd('camera.", 'mount.tracking.set',
                          'mount.goto', 'mount.sync', 'mount.jog.start', 'mount.connection.set'):
            self.assertNotIn(forbidden, actions, forbidden)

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
        # Regression: a focused range slider or local preview must update the
        # numeric input; otherwise a later numeric commit reads a stale value
        # and silently reverts SharpCap.
        bind_start = self.text.index('  function bindParamRange(name) {')
        bind_end = self.text.index('  function applyExposureInput() {', bind_start)
        block = self.text[bind_start:bind_end]
        self.assertIn("range.addEventListener('input'", block)
        self.assertIn("range.addEventListener('change'", block)
        self.assertIn('p.preview = value', block)
        self.assertIn('queueParamWrite(name, value)', block)
        self.assertIn('syncParamUi(name)', block)
        sync_start = self.text.index('  function syncParamUi(name) {')
        sync_end = self.text.index('  function renderParamControl(', sync_start)
        sync = self.text[sync_start:sync_end]
        self.assertIn('document.activeElement !== els.input', sync)
        self.assertIn('document.activeElement !== els.range', sync)
        self.assertIn('Number(Number(value).toFixed(6))', sync)
        self.assertIn('els.input.value', sync)
        for fn in ('function renderExposure(control, opened)',
                   'function renderGain(control, opened)'):
            self.assertIn(fn, self.text)
        self.assertIn("range.addEventListener('pointerdown'", block)
        self.assertIn("range.addEventListener('pointercancel'", block)

    def test_sliders_and_numeric_fields_apply_without_confirm_button(self):
        # Mobile UI: the slider commits on release; no separate Apply click.
        self.assertNotIn('id="exposureApply"', self.text)
        self.assertNotIn('id="gainApply"', self.text)
        self.assertNotIn('应用曝光', self.text)
        self.assertNotIn('应用增益', self.text)
        self.assertIn("function applyExposureInput()", self.text)
        self.assertIn("function applyGainInput()", self.text)
        self.assertIn("input.addEventListener('change'", self.text)
        self.assertIn("input.addEventListener('keydown'", self.text)
        bind = self.text[self.text.index('  function bindParamRange(name) {'):
                         self.text.index('  function applyExposureInput() {')]
        self.assertIn('applyExposureInput', self.text)
        self.assertIn('applyGainInput', self.text)
        self.assertIn("bindParamRange('Exposure')", self.text)
        self.assertIn("bindParamRange('Gain')", self.text)
        self.assertIn("if (event.key === 'Enter')", bind)
        self.assertIn("else if (event.key === 'Escape')", bind)

    def test_touch_steppers_open_inline_ms_editor_and_long_press(self):
        for needle in ('id="exposureMinus"', 'id="exposurePlus"',
                       'id="gainMinus"', 'id="gainPlus"',
                       'aria-label="减少曝光"', 'aria-label="增加曝光"',
                       'aria-label="减少增益"', 'aria-label="增加增益"'):
            self.assertIn(needle, self.text)
        controls_start = self.text.index(
            '<section class="card area-camera-controls" id="cameraControlsCard">')
        controls_end = self.text.index('</section>', controls_start) + len('</section>')
        header = self.text[controls_start:controls_end]
        self.assertIn('id="exposureRead"', header)
        self.assertIn('id="exposureInput"', header)
        self.assertIn('<span class="unit">ms</span>', header)
        self.assertIn('aria-label="曝光数值（毫秒）"', header)
        self.assertIn('id="gainRead"', header)
        self.assertIn('id="gainInput"', header)
        self.assertNotIn(' type="range"', header.split('id="exposureRange"')[0][-80:])
        self.assertIn("fmtExposure(value)", self.text)
        self.assertIn("value >= 1000", self.text)
        self.assertIn("(value / 1000)", self.text)
        self.assertIn("queueParamWrite(name, quantize(value, step, bounds[0], bounds[1]))", self.text)
        self.assertIn('setTimeout(() => {', self.text)
        self.assertIn('}, 450);', self.text)
        self.assertIn('}, 120);', self.text)
        self.assertIn("clearParamHold(name, true)", self.text)
        self.assertIn('function cancelParamInteractions()', self.text)
        self.assertIn('p.writing', self.text)
        self.assertIn('while (p.desired != null)', self.text)
        self.assertIn('state.params[name]', self.text)
        for name in ('Exposure', 'Gain'):
            self.assertIn("params: {Exposure: paramState(), Gain: paramState()}", self.text)
        self.assertIn('100 : current >= 100 ? 10', self.text)
        self.assertIn('Math.max(delta, res)', self.text)
        for preset in ('10, 50, 100, 250, 500, 1000, 2000, 5000, 10000',
                       '0, 50, 100, 200, 300, 400, 600'):
            self.assertIn(preset, self.text)
        self.assertIn('preset-extra', self.text)
        self.assertIn('更多', self.text)

    def test_live_stacking_controls_active_session_only(self):
        start = self.text.index('<details class="card area-livestack fold-card" id="liveStackCard">')
        end = self.text.index('</details>', start) + len('</details>')
        card = self.text[start:end]
        self.assertNotIn(' open', card[:200])
        for needle in ('id="liveStackSummary"', 'id="liveStackStateRead"',
                       'id="liveStackFramesRead"', 'id="liveStackTotalRead"',
                       'id="liveStackDriftRead"', 'id="liveStackPauseBtn"',
                       'id="liveStackResumeBtn"', 'id="liveStackAutoStretchBtn"',
                       'id="liveStackAutoBalanceBtn"', 'id="liveStackSaveStackBtn"',
                       'id="liveStackSaveViewedBtn"', 'id="liveStackSaveRead"',
                       'id="liveStackResetBtn"', 'id="liveStackNote"'):
            self.assertIn(needle, card)
        for forbidden in ('开始叠加', '停止叠加', 'liveStackStart', 'liveStackStop'):
            self.assertNotIn(forbidden, card)
        for forbidden in ('startLiveStack', 'stopLiveStack',
                          'livestack.start', 'livestack.stop'):
            self.assertNotIn(forbidden, self.text)
        # In the single-column flow the card sits after preview and before capture/features.
        self.assertLess(self.text.index('class="card area-preview'), start)
        self.assertLess(start, self.text.index('<details class="card area-capture fold-card" id="captureCard">'))
        self.assertLess(start, self.text.index('<details class="card area-features fold-card" id="sharpcapCard">'))
        self.assertLess(start, self.text.index('<details class="card area-binning fold-card">'))
        # The page polls status, dispatches explicit actions and saves 16-bit stack by default.
        self.assertIn("cmdRetryRead('livestack.status', {}, 1)", self.text)
        self.assertIn("cmd('livestack.action', {action: action}, 45000)", self.text)
        self.assertIn("cmd('livestack.save', params, 45000)", self.text)
        self.assertIn("{mode: 'stack', bit_depth: 16}", self.text)
        self.assertIn("{mode: 'viewed'}", self.text)
        self.assertNotIn('filename', card)
        self.assertIn("await uiConfirm(t('重置实时叠加？", self.text)
        self.assertNotIn('window.confirm(', self.text)
        self.assertIn("不会启动或停止叠加", self.text)

    def test_single_column_layout_and_card_order(self):
        self.assertNotIn('<div class="column', self.text)
        self.assertNotIn('.column { display: contents; }', self.text)
        self.assertNotIn('@media (max-width: 999px)', self.text)
        self.assertNotIn('grid-template-columns: minmax(0, 46fr) minmax(0, 54fr)', self.text)
        self.assertNotIn('.area-preview { order:', self.text)
        self.assertIn('--content-width: 760px;', self.text)
        self.assertIn('grid-template-columns: minmax(0, 1fr);', self.text)
        self.assertIn('max-width: var(--content-width);', self.text)
        self.assertIn('.top-inner {', self.text)
        self.assertIn('max-width: var(--content-width);', self.text)
        markers = (
            '<section class="card area-camera" id="cameraCard">',
            '<section class="card area-mount">',
            '<section class="card area-camera-controls" id="cameraControlsCard">',
            '<section class="card area-catalog">',
            '<details class="card area-preview fold-card" id="livePreviewCard">',
            '<details class="card area-livestack fold-card" id="liveStackCard">',
            '<details class="card area-capture fold-card" id="captureCard">',
            '<details class="card area-features fold-card" id="sharpcapCard">',
            '<details class="card area-display fold-card">',
            '<details class="card area-binning fold-card">',
            '<details class="card area-format fold-card" id="formatCard">',
            '<details class="card area-thermal fold-card" id="thermalCard">',
            '<details class="card area-native fold-card" id="nativeCard">',
            '<details class="card diag area-diag">',
        )
        positions = [self.text.index(marker) for marker in markers]
        self.assertEqual(positions, sorted(positions))
        main_start = self.text.index('<main class="layout">')
        main_end = self.text.index('</main>', main_start)
        self.assertLess(main_start, positions[0])
        self.assertLess(positions[-1], main_end)

        camera_start = positions[0]
        mount_start = positions[1]
        controls_start = positions[2]
        catalog_start = positions[3]
        camera_card = self.text[camera_start:mount_start]
        for needle in ('id="cameraName"', 'id="cameraState"', 'id="cameraPicker"',
                       'id="cameraListRead"', 'id="captureInfo"'):
            self.assertIn(needle, camera_card)
        for needle in ('id="exposureRange"', 'id="gainRange"', 'id="cameraNote"'):
            self.assertNotIn(needle, camera_card)
        controls_card = self.text[controls_start:catalog_start]
        self.assertIn('曝光与增益', controls_card)
        for needle in ('id="exposureRead"', 'id="exposureInput"', 'id="exposureRange"',
                       'id="exposureMinus"', 'id="exposurePlus"', 'id="exposurePresets"',
                       'id="gainRead"', 'id="gainInput"', 'id="gainRange"',
                       'id="gainMinus"', 'id="gainPlus"', 'id="gainPresets"',
                       'id="cameraNote"'):
            self.assertIn(needle, controls_card)
        for needle in ('id="cameraName"', 'id="cameraPicker"', 'id="cameraList"'):
            self.assertNotIn(needle, controls_card)

        self.assertIn('@media (max-width: 599px)', self.text)
        mobile_start = self.text.index('@media (max-width: 599px)')
        mobile_end = self.text.index('@media (max-width: 359px)', mobile_start)
        mobile = self.text[mobile_start:mobile_end]
        self.assertIn('.layout { padding: 4px 8px 8px; gap: 6px; }', mobile)
        self.assertIn('.stretch-grid { grid-template-columns: 1fr; }', mobile)
        for needle in ('min-height: 48px', 'min-height: 64px', 'font-size: 16px',
                       'touch-action: pan-y', 'touch-action: none',
                       'width: 32px; height: 32px'):
            self.assertIn(needle, self.text)
        self.assertIn("window.addEventListener('offline'", self.text)
        self.assertIn("setPill('connPill', t('网络断开'), 'bad')", self.text)
        self.assertIn('.status-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: nowrap;', self.text)
        self.assertIn("$('cameraName').title = $('cameraName').textContent;", self.text)

    def test_long_press_menus_and_selection_suppressed_outside_inputs(self):
        body_start = self.text.index('  body {')
        body_css = self.text[body_start:self.text.index('  img { -webkit-user-drag: none; }', body_start)]
        self.assertIn('-webkit-touch-callout: none;', body_css)
        self.assertIn('-webkit-user-select: none;', body_css)
        self.assertIn('user-select: none;', body_css)
        guard_css = self.text[self.text.index('  input, textarea, select, [contenteditable="true"], #diagText {'):
                              self.text.index('  img { -webkit-user-drag: none; }')]
        for needle in ('input, textarea, select, [contenteditable="true"], #diagText',
                       '-webkit-touch-callout: default;',
                       '-webkit-user-select: text;',
                       'user-select: text;'):
            self.assertIn(needle, guard_css)
        guard_js = self.text[self.text.index('  function isNativeTextTarget(target) {'):
                             self.text.index('  function bindUi() {')]
        for needle in ("document.addEventListener('contextmenu'",
                       "document.addEventListener('selectstart'",
                       "document.addEventListener('dragstart'",
                       "el.closest('input, textarea, select, [contenteditable=\"true\"], #diagText')",
                       'event.preventDefault();'):
            self.assertIn(needle, guard_js)
        self.assertIn('bindTouchGuards();', self.text[self.text.index('  function bindUi() {'):])

    def test_wider_theme_aware_scrollbars(self):
        for needle in ('--scrollbar-size: 22px;',
                       ':root[data-compact="true"] { --scrollbar-size: 18px; }',
                       '--scrollbar-track: #0c1520;',
                       '--scrollbar-thumb-hover: #617b99;',
                       '--scrollbar-track: #dfe9f3;',
                       '--scrollbar-track: #120303;',
                       'html::-webkit-scrollbar,',
                       '.results.direct-list::-webkit-scrollbar,',
                       'details.diag pre::-webkit-scrollbar,',
                       '.display-panel::-webkit-scrollbar',
                       'width: var(--scrollbar-size);',
                       'background: var(--scrollbar-thumb);',
                       'background: var(--scrollbar-thumb-hover);',
                       'background: var(--scrollbar-thumb-active);',
                       'scrollbar-color: var(--scrollbar-thumb) var(--scrollbar-track);',
                       'scrollbar-width: auto;'):
            self.assertIn(needle, self.text)

    def test_overscroll_and_theme_color_metadata(self):
        self.assertIn('<meta name="theme-color" content="#070b12">', self.text)
        self.assertIn('html, body { min-height: 100%; overscroll-behavior: contain; }', self.text)
        self.assertIn("const THEME_COLORS = { dark: '#070b12', light: '#eef4fa', red: '#030000', 'deep-red': '#080000' };",
                      self.text)
        self.assertIn('[data-theme="deep-red"]', self.text)
        self.assertIn('data-theme-choice="deep-red"', self.text)
        self.assertIn("document.querySelector('meta[name=\"theme-color\"]')", self.text)
        self.assertIn("meta.setAttribute('content', THEME_COLORS[normalizeTheme(theme)]);",
                      self.text)
        theme_fn = self.text[self.text.index('  function applyTheme(theme) {'):
                             self.text.index('  function setTheme(theme) {')]
        self.assertIn('const next = normalizeTheme(theme);', theme_fn)
        self.assertIn("document.documentElement.setAttribute('data-theme', next);", theme_fn)
        self.assertIn('syncThemeColor(next);', theme_fn)
        bootstrap = self.text[self.text.index('<script>'):
                               self.text.index("var storedBrightness")]
        self.assertIn("theme === 'deep-red' ? '#080000'", bootstrap)
        self.assertIn("theme === 'red' ? '#030000'", bootstrap)
        self.assertIn("theme === 'light' ? '#eef4fa' : '#070b12'", bootstrap)

    def test_jog_pointer_ownership_and_slip_out_stop(self):
        start = self.text.index("document.querySelectorAll('.jog[data-axis]')")
        end = self.text.index("$('trackingBtn').addEventListener", start)
        block = self.text[start:end]
        self.assertIn('state.jogPointer', block)
        self.assertIn('event.isPrimary === false', block)
        self.assertIn("pointermove", block)
        self.assertIn('const slack = 8', block)
        self.assertIn('getBoundingClientRect()', block)
        self.assertIn('releaseJogPointer(event.pointerId)', block)
        self.assertIn('pointercancel', block)
        self.assertIn('lostpointercapture', block)
        self.assertNotIn('pointerleave', block)
        self.assertIn('keydown', block)
        self.assertIn('keyup', block)
        self.assertIn('setPointerCapture(event.pointerId)', block)
        self.assertIn("button.classList.add('held')", block)
        release = self.text[self.text.index('  function releaseJogPointer(pointerId) {'):
                            self.text.index('  async function stopJog() {')]
        self.assertIn('if (!pointer || pointer.pointerId !== pointerId) return;', release)
        self.assertIn('stopJog()', release)

    def test_stop_feedback_requires_confirmation(self):
        start = self.text.index('async function stopJog()')
        end = self.text.index('async function pollJog()', start)
        block = self.text[start:end]
        self.assertIn('停止未确认，请检查底座', block)
        self.assertIn('outcome = {ok: false, pending: true, error}', block)
        self.assertIn('outcome.ok = false', block)
        self.assertNotIn("if (user) toast('已停止移动', 'ok');", block)
        self.assertIn('confirmed', block)
        self.assertIn('offline', block)
        offline = self.text[self.text.index("window.addEventListener('offline'"):
                            self.text.index('  bindUi();')]
        self.assertNotIn('已停止移动', offline)
        self.assertIn('停止未确认', offline)

    def test_catalog_selection_and_query_reset_contract(self):
        self.assertIn('function clearCatalogSelection()', self.text)
        self.assertIn('function appendCatalogResults()', self.text)
        self.assertIn('id="catalogMore"', self.text)
        self.assertIn('显示更多（剩余 ', self.text)
        self.assertIn("button.classList.toggle('selected', selected)", self.text)
        self.assertIn("button.setAttribute('aria-pressed', selected ? 'true' : 'false')", self.text)
        self.assertIn("gotoButton.textContent = targetName ? t('前往 {name}', {name: targetName}) : t('前往目标')", self.text)
        start = self.text.index("$('catalogSearch').addEventListener('input'")
        end = self.text.index("$('catalogMore').addEventListener", start)
        block = self.text[start:end]
        self.assertIn('clearCatalogSelection()', block)
        self.assertIn('catalogSeq += 1', block)
        search = self.text[self.text.index('async function catalogSearch()'):
                           self.text.index('function appendCatalogResults()')]
        self.assertIn('if (seq !== state.catalogSeq) return;', search)
        goto = self.text[self.text.index('async function gotoSelectedTarget()'):
                         self.text.index('function pollGoto(')]
        self.assertIn('state.gotoStarting', goto)
        self.assertIn('state.gotoStarting = true;', goto)
        self.assertIn('state.gotoStarting = false;', goto)
        self.assertNotIn('window.confirm', goto)
        self.assertLess(goto.index('mountState.tracking'), goto.index("cmd('mount.goto'"))

    def test_target_actions_keep_goto_left_and_above_results(self):
        start = self.text.index('<section class="card area-catalog">')
        end = self.text.index('</section>', start)
        card = self.text[start:end]
        self.assertIn('<div class="target-actions">', card)
        self.assertLess(card.index('id="gotoSelected"'), card.index('id="catalogSearchBtn"'))
        self.assertLess(card.index('id="catalogSearchBtn"'), card.index('id="catalogResults"'))
        self.assertLess(card.index('id="catalogResults"'), card.index('id="targetInfo"'))
        self.assertIn('.target-actions { display: flex; align-items: stretch;', self.text)
        self.assertIn('.target-actions #gotoSelected { flex: 1 1 auto; min-width: 0; }', self.text)
        self.assertIn('.target-actions #catalogSearchBtn { flex: 0 0 auto;', self.text)
        self.assertIn('.target-actions .btn.subtle {', self.text)
        self.assertIn("$('catalogSearchBtn').classList.toggle('subtle', direct);", self.text)

    def test_goto_surfaces_altitude_preflight_errors(self):
        start = self.text.index('async function gotoSelectedTarget()')
        end = self.text.index('function pollGoto(', start)
        block = self.text[start:end]
        self.assertIn("'below_horizon'", block)
        self.assertIn("'site_unavailable'", block)
        self.assertIn('目标高度角低于安全限位，已拒绝 GoTo', block)
        self.assertIn('无法读取底座站点位置或恒星时，已拒绝 GoTo', block)

    def test_mount_verification_rows_sit_at_bottom_of_mount_card(self):
        start = self.text.index('<section class="card area-mount">')
        end = self.text.index('</section>', start)
        card = self.text[start:end]
        for element_id in ('mountName', 'trackingBtn', 'jogStop', 'jogState', 'mountNote',
                           'mountState', 'mountSite'):
            self.assertIn('id="%s"' % element_id, card)
        verify = card.index('<div class="mount-verify">')
        self.assertGreater(verify, card.index('id="mountNote"'))
        self.assertGreater(card.index('id="mountState"'), verify)
        self.assertGreater(card.index('id="mountSite"'), card.index('id="mountState"'))
        self.assertLess(card.index('id="mountName"'), card.index('id="trackingBtn"'))
        self.assertLess(card.index('id="trackingBtn"'), card.index('id="jogState"'))

    def test_read_only_site_location_is_displayed(self):
        self.assertIn('id="mountSite"', self.text)
        self.assertIn('<span>站点位置</span>', self.text)
        start = self.text.index('function renderMountSite(')
        end = self.text.index('function renderMount(', start)
        block = self.text[start:end]
        self.assertIn('site.selected', block)
        self.assertIn('site.available', block)
        self.assertIn('latitude_deg', block)
        self.assertIn('longitude_deg', block)
        self.assertIn('site_source', block)
        self.assertIn("'N' : 'S'", block)
        self.assertIn("'E' : 'W'", block)
        self.assertIn("t('站点位置不可用')", block)
        self.assertIn("t('ASCOM 驱动')", block)
        self.assertIn("t('底座代理')", block)
        self.assertNotIn('input', block.lower())
        mount_start = self.text.index('function renderMount(')
        mount_end = self.text.index('function renderRates(', mount_start)
        render_block = self.text[mount_start:mount_end]
        self.assertIn('renderMountSite(snapshot.site)', render_block)
        self.assertIn('renderMountSite(null)', render_block)
        for key in ('站点位置', '站点位置不可用', 'ASCOM 驱动', '底座代理'):
            self.assertIn('"%s":' % key, self.text)

    def test_toast_lives_in_sticky_header_and_never_overlays_controls(self):
        header_start = self.text.index('<header class="top">')
        header_end = self.text.index('</header>', header_start)
        header = self.text[header_start:header_end]
        self.assertIn('id="toast"', header)
        self.assertNotIn("toast('已连接', 'ok')", self.text)
        toast_start = self.text.index('  .toast {')
        toast_end = self.text.index('  .toast.ok {', toast_start)
        css = self.text[toast_start:toast_end]
        self.assertNotIn('position: fixed', css)
        self.assertNotIn('bottom:', css)
        self.assertIn('grid-column: 1 / -1', css)
        self.assertNotIn('cancelParamHold', self.text)
        start = self.text.index('  function clearParamHold(')
        end = self.text.index('  function cancelParamInteractions()', start)
        block = self.text[start:end]
        self.assertLess(block.index('p.holding = false'),
                        block.index('releasePointerCapture'))

    def test_sync_confirms_but_goto_requires_tracking_without_dialog(self):
        start = self.text.index("cmd('mount.sync'")
        before = self.text[max(0, start - 1200):start]
        self.assertIn('await uiConfirm(', before)
        self.assertNotIn('window.confirm(', self.text)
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
        self.assertIn('await uiConfirm(', block)
        self.assertLess(block.index('await uiConfirm('),
                        block.index("cmd('mount.tracking.set'"))
        self.assertIn('m.can_set_tracking', block)
        self.assertIn('m.slewing', block)
        self.assertIn('state.jog', block)
        render = self.text[self.text.index('function renderTrackingButton('):
                           self.text.index('function renderMount(')]
        self.assertIn('m.can_set_tracking', render)
        self.assertIn('state.trackingBusy', render)

    def test_mount_corner_has_crosshair_state_button(self):
        mount_start = self.text.index('<section class="card area-mount">')
        mount_end = self.text.index('</section>', mount_start)
        mount = self.text[mount_start:mount_end]
        heading_end = mount.index('</h2>') + len('</h2>')
        heading = mount[:heading_end]
        self.assertEqual(heading.count('id="reticuleBtn"'), 1)
        self.assertIn('<button id="reticuleBtn" class="reticule-btn" type="button" '
                      'aria-pressed="false"', heading)
        self.assertIn('disabled>十字准线</button>', heading)
        self.assertEqual(self.text.count('id="reticuleBtn"'), 1)
        self.assertNotIn('Alternative Crosshair', self.text)
        self.assertNotIn('Single Crosshair', self.text)
        self.assertIn('.reticule-btn {', self.text)
        self.assertIn('.reticule-btn[aria-pressed="true"]', self.text)
        self.assertIn('.reticule-btn:disabled', self.text)
        start = self.text.index('async function toggleReticule()')
        end = self.text.index('function boundsFor(', start)
        block = self.text[start:end]
        self.assertIn("cmd('sharpcap.reticule.set'", block)
        self.assertIn('{enabled: enabled}', block)
        self.assertIn('state.reticule.active !== true', block)
        self.assertIn('state.reticule.available', block)
        self.assertNotIn("cmd('mount.", block)
        self.assertNotIn("cmd('camera.", block)
        sync = self.text[self.text.index('function syncReticuleButton()'):
                         self.text.index('function renderReticule(', 0)]
        self.assertIn("button.setAttribute('aria-pressed'", sync)
        self.assertIn('!available || state.reticuleBusy', sync)
        self.assertIn("$('reticuleBtn').addEventListener('click', () => { toggleReticule(); })", self.text)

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
        self.assertIn('在浏览器中控制 SharpCap，照片保存在电脑上', self.text)
        for dynamic_hint in ('请先开启 Tracking 再 GoTo',
                             '指向偏差过大，请先解析并同步',
                             '正在采集：参数可能被拒绝'):
            self.assertIn(dynamic_hint, self.text)

    def test_live_preview_is_optional_closed_by_default_and_stops_on_hide(self):
        start = self.text.index('<details class="card area-preview fold-card" id="livePreviewCard">')
        end = self.text.index('</details>', start)
        card = self.text[start:end]
        self.assertNotIn(' open', card[:140])
        self.assertIn('id="livePreviewImage"', card)
        self.assertIn('id="livePreviewStart"', card)
        self.assertIn('id="livePreviewStop"', card)
        self.assertIn('max_frames: 240, max_seconds: 60, max_edge: 960, jpeg_quality: 72', self.text)
        self.assertIn('const LIVE_PREVIEW_TARGET_INTERVAL_MS = 280;', self.text)
        self.assertIn('Math.max(0, LIVE_PREVIEW_TARGET_INTERVAL_MS - elapsed)', self.text)
        self.assertIn('requestStartedAt', self.text)
        self.assertIn("'Authorization': 'Bearer ' + state.token", self.text)
        self.assertIn("'X-Preview-Session': sessionId", self.text)
        self.assertNotIn('/api/live/frame?', self.text)
        visibility = self.text[self.text.index("document.addEventListener('visibilitychange'"):
                               self.text.index("window.addEventListener('pagehide'")]
        self.assertIn('stopLivePreviewBeacon()', visibility)
        pagehide = self.text[self.text.index("window.addEventListener('pagehide'"):
                             self.text.index("window.addEventListener('offline'")]
        self.assertIn('stopLivePreviewBeacon()', pagehide)
        offline = self.text[self.text.index("window.addEventListener('offline'"):
                            self.text.index("window.addEventListener('online'")]
        self.assertIn('stopLivePreviewBeacon()', offline)
        self.assertIn("$('livePreviewCard').addEventListener('toggle'", self.text)
        self.assertIn('在浏览器中控制 SharpCap，照片保存在电脑上', self.text)

    def test_login_uses_plain_language_and_advanced_credential_option(self):
        login_start = self.text.index('<section id="login"')
        login_end = self.text.index('</section>', login_start)
        login = self.text[login_start:login_end]
        self.assertIn('在浏览器中控制 SharpCap，照片保存在电脑上', login)
        self.assertIn('placeholder="输入启动器上显示的 6 位连接码"', login)
        self.assertIn('>连接 SharpCap<', login)
        self.assertNotIn('不保存图像', self.text)
        self.assertNotIn('完整 token', login)
        self.assertNotIn('短码或 token', login)
        self.assertIn('<summary>高级连接选项</summary>', login)
        self.assertIn('id="advancedTokenInput"', login)
        self.assertIn('>使用完整凭证连接<', login)
        self.assertNotIn(' open', login[:login.index('id="advancedLogin"')])
        self.assertIn(r'/^\d{6}$/.test(value)', self.text)
        self.assertIn('value.length < 16', self.text)
        self.assertIn("$('advancedConnectBtn').addEventListener('click', connectWithFullCredential)", self.text)
        self.assertIn("placeholder=\"输入完整连接凭证\"", login)

    def test_astronomy_night_modes_and_browser_only_preferences(self):
        for needle in (':root[data-theme="red"]',
                       'filter: brightness(var(--ui-brightness, 1))',
                       ':root[data-high-contrast="true"]',
                       ':root:not([data-compact="true"]) .btn',
                       ':root[data-compact="true"] { --scrollbar-size: 18px; }',
                       'data-theme-choice="red"',
                       'id="displaySheet"',
                       'id="brightnessRange"',
                       'id="brightnessRead"',
                       'id="contrastToggle"',
                       'id="compactToggle"',
                       'id="displayClose"',
                       "const DISPLAY_KEY = 'sharpcap-control-display'",
                       "const BRIGHTNESS_KEY = 'sharpcap-control-brightness'",
                       "getAttribute('data-compact') === 'true'",
                       'slack + 12'):
            self.assertIn(needle, self.text)
        self.assertIn('<div id="displaySheet" class="display-sheet" hidden>', self.text)
        self.assertNotIn('data-theme="red" data', self.text)
        self.assertNotIn('data-glove', self.text)
        self.assertNotIn('戴手套', self.text)
        self.assertIn('--ui-brightness', self.text)
        self.assertIn('data-high-contrast', self.text)
        self.assertIn('data-compact', self.text)
        sheet = self.text[self.text.index('<div id="displaySheet"'):]
        sheet = sheet[:sheet.index('</div>\n\n<script>')]
        for label in ('显示与夜视', '红色夜视', '高对比度大按钮', '紧凑模式',
                      '整体亮度', '深色', '浅色'):
            self.assertIn(label, sheet)
        self.assertNotIn('戴手套模式', sheet)

    def test_qr_pairing_reads_fragment_once_and_uses_temporary_session(self):
        self.assertIn("location.hash", self.text)
        self.assertIn("history.replaceState(null, '', location.pathname + location.search)", self.text)
        self.assertIn("'/api/pair/redeem'", self.text)
        self.assertIn(r"/^#pair=([A-Za-z0-9_-]{16,128})$/", self.text)
        start = self.text.index('async function redeemPairing(')
        end = self.text.index('async function captureViewedImage()', start)
        block = self.text[start:end]
        self.assertIn("pairing_token: pairToken", block)
        self.assertIn("data.session_token", block)
        self.assertNotIn('localStorage', block)
        self.assertNotIn('sessionStorage', block)
        self.assertLess(self.text.index('history.replaceState'),
                        self.text.index('redeemPairing(pairMatch[1])'))
        self.assertIn('二维码配对已失效，请在电脑启动器刷新二维码', self.text)
        self.assertIn('正在通过二维码配对…', self.text)


    def test_local_auto_login_reads_fragment_once_and_uses_temporary_session(self):
        self.assertIn("'/api/local/redeem'", self.text)
        self.assertIn(r"/^#local=([A-Za-z0-9_-]{16,128})$/", self.text)
        start = self.text.index('async function redeemLocalLogin(')
        end = self.text.index('async function captureViewedImage()', start)
        block = self.text[start:end]
        self.assertIn("login_token: localToken", block)
        self.assertIn("data.session_token", block)
        self.assertNotIn('localStorage', block)
        self.assertNotIn('sessionStorage', block)
        self.assertLess(self.text.index('history.replaceState'),
                        self.text.index('redeemLocalLogin(localMatch[1])'))
        self.assertIn('本机自动登录已失效，请输入启动器上显示的 6 位连接码。', self.text)
        self.assertIn('正在本机自动登录…', self.text)

    def test_rate_labels_are_compact_and_toolbar_keeps_select_wide(self):
        start = self.text.index('  function rateOptionLabel(rate)')
        end = self.text.index('  function toast(', start)
        block = self.text[start:end]
        self.assertIn('multiple_of_sidereal', block)
        self.assertIn("mult + 'x · ' + trimNum(deg, 3) + '°/s'", block)
        self.assertIn('rateOptionLabel(rate)', self.text)
        self.assertNotIn("option.textContent = rate.label ||", self.text)
        self.assertIn("option.title = rate.label", self.text)
        self.assertIn("select.title = selectedRate && selectedRate.label ? selectedRate.label : ''", self.text)
        self.assertIn("$('rateSelect').addEventListener('change'", self.text)
        self.assertIn('grid-template-columns: minmax(112px, 0.85fr) minmax(0, 1.5fr)', self.text)
        self.assertNotIn('@media (max-width: 999px)', self.text)
        start = self.text.index('@media (max-width: 599px)')
        end = self.text.index('@media (max-width: 359px)', start)
        mobile = self.text[start:end]
        self.assertIn('.mount-toolbar { grid-template-columns: minmax(112px, 0.85fr) minmax(0, 1.5fr); margin-bottom: 3px; }', mobile)
        self.assertIn('.mount-toolbar .tracking-btn { font-size: 13px; padding: 10px 8px; }', mobile)


    def test_stop_confirmation_requires_evidence_and_persists(self):
        self.assertIn('id="stopNotice"', self.text)
        self.assertIn('role="alert"', self.text)
        self.assertIn('function evaluateMountStopResult(', self.text)
        self.assertIn('function evaluateJogStopResult(', self.text)
        self.assertIn('function evaluateStopStatus(', self.text)
        evaluate = self.text[self.text.index('function evaluateMountStopResult('):
                             self.text.index('function toast(', self.text.index('function evaluateMountStopResult('))]
        self.assertIn('result.stopped !== true', evaluate)
        self.assertIn('identityKey !== expectedIdentity', evaluate)
        self.assertIn('snapshot.state.slewing !== false', evaluate)
        self.assertIn("jog.stop_pending === true || jog.state !== 'idle'", evaluate)
        self.assertIn("mountIdentityKey", evaluate)
        start = self.text.index('async function stopMotion(')
        end = self.text.index('async function pollJog(', start)
        block = self.text[start:end]
        self.assertIn('evaluateMountStopResult', block)
        self.assertIn('evaluateJogStopResult', block)
        self.assertIn('evaluateStopStatus', block)
        self.assertIn('const attempts = 4;', block)
        self.assertIn('nextMountStatusMeta()', block)
        self.assertIn('applyMountStatus(status, meta)', block)
        self.assertIn("setStopPhase(token, 'unconfirmed'", block)
        self.assertIn("setStopPhase(token, 'ready')", block)
        self.assertIn("toast(t('停止未确认，请检查底座'), 'bad')", block)
        self.assertNotIn('mount.tracking.set', block)
        finally_block = block[block.rindex('    } finally {'):]
        self.assertNotIn('stopState.phase', finally_block)
        self.assertNotIn("已停止移动", finally_block)
        self.assertEqual(block.count("t('已停止移动')"), 1)
        self.assertIn('releaseJogPointerIfDisabled()', self.text)
        self.assertIn("document.querySelectorAll('.jog[data-axis]')", self.text)
        self.assertNotIn("document.querySelectorAll('.jog').forEach", self.text)
        self.assertIn("$('jogStop').disabled = false;", self.text)

    def test_keyboard_jog_release_contract(self):
        self.assertIn('function jogKeyToken(event)', self.text)
        self.assertIn('function releaseKeyboardJog(button, keyToken)', self.text)
        start = self.text.index("document.querySelectorAll('.jog[data-axis]')")
        end = self.text.index("$('trackingBtn').addEventListener", start)
        block = self.text[start:end]
        self.assertIn('event.repeat', block)
        self.assertIn('source:', block)
        self.assertIn('key: keyToken', block)
        self.assertIn("button.addEventListener('blur'", block)
        self.assertIn("button.addEventListener('focusout'", block)
        self.assertIn('releaseKeyboardJog(button, keyToken)', block)
        self.assertIn("window.addEventListener('keyup'", self.text)
        self.assertIn('releaseKeyboardJog(null, keyToken)', self.text)
        self.assertIn('}, true);', self.text[self.text.index("window.addEventListener('keyup'"):
                                             self.text.index("window.addEventListener('keyup'") + 260])
        self.assertIn('releaseJogPointerIfDisabled()', self.text)
        start = self.text.index('async function startJog(')
        end = self.text.index('async function refreshMountUntilSettled(', start)
        startjog = self.text[start:end]
        self.assertIn("if (token !== state.jogToken)", startjog)
        self.assertIn("cmd('mount.jog.stop', {lease_id: jog.lease_id})", startjog)
        self.assertIn('event.isPrimary === false', block)
        self.assertIn('const slack = 8', block)

    def test_catalog_reset_clears_nonempty_results_contract(self):
        self.assertIn('function resetCatalogView()', self.text)
        reset = self.text[self.text.index('function resetCatalogView()'):
                          self.text.index('function selectTarget(', self.text.index('function resetCatalogView()'))]
        self.assertIn('state.catalogTargets = []', reset)
        self.assertIn("$('catalogResults').innerHTML = ''", reset)
        self.assertIn('$(\'catalogMore\').hidden = true', reset)
        self.assertIn('updateFeatureButtons()', reset)
        clear = self.text[self.text.index('function clearCatalogSelection()'):
                          self.text.index('function resetCatalogView()')]
        self.assertIn('if (!state.gotoJob) $(\'targetInfo\').textContent = \'\';', clear)
        start = self.text.index("$('catalogSearch').addEventListener('input'")
        end = self.text.index("$('catalogMore').addEventListener", start)
        block = self.text[start:end]
        self.assertIn('resetCatalogView()', block)
        self.assertIn('clearCatalogSelection()', block)
        self.assertIn('catalogSeq += 1', block)
        goto = self.text[self.text.index('async function gotoSelectedTarget()'):
                         self.text.index('function pollGoto(')]
        self.assertIn('if (!target || state.gotoJob || state.gotoStarting) return;', goto)

    def test_camera_snapshot_race_and_readback_contract(self):
        self.assertIn('function paramSnapshotAccept(name, meta, force = false)', self.text)
        accept = self.text[self.text.index('function paramSnapshotAccept('):
                           self.text.index('function invalidateParamIntents(', self.text.index('function paramSnapshotAccept('))]
        self.assertIn('meta.basis[name] !== p.localSeq', accept)
        self.assertIn('p.writing || p.holding || p.dragging || p.editing', accept)
        self.assertIn('meta.seq < p.lastAcceptedReadSeq', accept)
        self.assertIn('function cameraWriteSnapshotAccept(name, meta, camera)', self.text)
        invalidate = self.text[self.text.index('function invalidateParamIntents()'):
                               self.text.index('function renderCamera(')]
        self.assertIn('p.localSeq += 1', invalidate)
        self.assertIn('p.drainToken += 1', invalidate)
        self.assertIn('p.writing = false', invalidate)
        self.assertIn('function renderCamera(camera, options)', self.text)
        camera = self.text[self.text.index('function renderCamera(camera, options)'):
                           self.text.index('function paramControl(name)')]
        self.assertIn('opts.writeParam', camera)
        self.assertIn('renderParamControl(name, controls[name], opened)', camera)
        self.assertIn('paramSnapshotAccept(name, meta, forceParams)', camera)
        self.assertIn('deviceLost', camera)
        self.assertIn('state.cameraReadAppliedSeq', camera)
        drain_start = self.text.index('async function drainParamWrites(name)')
        drain_end = self.text.index('function clearParamHold(', drain_start)
        drain = self.text[drain_start:drain_end]
        self.assertIn('const drainToken = ++p.drainToken;', drain)
        self.assertIn('const drainEpoch = state.cameraDeviceEpoch;', drain)
        self.assertIn('cameraWriteSnapshotAccept(name, writeMeta, camera)', drain)
        self.assertIn('const writeMeta = cameraRequestMeta();', drain)
        self.assertIn('p.localSeq += 1', drain)
        self.assertNotIn('control.value != null ? Number(control.value) : target', drain)
        self.assertNotIn('已恢复设备读回值', drain)
        self.assertIn("t('{label} 写入未确认：设备未返回读回值'", drain)
        self.assertIn("t('{label} 失败：{message}'", drain)
        self.assertIn('renderCamera(camera, {', drain)
        self.assertIn("source: 'write'", drain)
        self.assertIn('writeParam: name', drain)
        refresh = self.text[self.text.index('async function refreshAll()'):
                            self.text.index('function startPolling()')]
        self.assertIn('cameraRequestMeta()', refresh)
        self.assertIn('nextMountStatusMeta()', refresh)
        self.assertIn('applyMountStatus(values.mount, mountMeta)', refresh)
        self.assertIn("source: 'read'", refresh)
        polling = self.text[self.text.index('function startPolling()'):
                            self.text.index('async function connect()')]
        self.assertIn('cameraRequestMeta()', polling)
        self.assertIn('nextMountStatusMeta()', polling)
        self.assertIn('applyMountStatus(mount, mountMeta)', polling)
        self.assertIn("source: 'read'", polling)
        apply = self.text[self.text.index('async function applyControl('):
                          self.text.index('async function applyDisplay(', self.text.index('async function applyControl('))]
        self.assertIn('cameraRequestMeta()', apply)
        self.assertIn('serverSnapshot: true', apply)
        self.assertNotIn("'preview.", self.text)

    def test_batch4_save_labels_night_mode_confirm_stop_and_reasons(self):
        # Save semantics: header saves the display-stretched view; raw capture is separate.
        header_start = self.text.index('<header class="top">')
        header_end = self.text.index('</header>', header_start)
        header = self.text[header_start:header_end]
        self.assertIn('id="captureText1">保存画面<', header)
        self.assertIn('id="captureText2" class="sr-only">含显示拉伸<', header)
        self.assertIn('aria-label="保存当前显示画面（含显示拉伸）"', header)
        self.assertIn('>原始拍摄<', self.text)
        self.assertIn('>停底座<', header)
        self.assertIn('id="activeFocuserTask"', header)
        self.assertIn('id="activeFocuserStop"', header)
        self.assertIn("$('activeFocuserStop').addEventListener('click', stopFocuser)", self.text)
        self.assertIn("state.focuserStopUnconfirmed = true", self.text)
        self.assertIn("停止调焦未确认；请检查调焦器状态后重新确认停止。", self.text)
        for stop_id in ('#headerStop', '#recordStopBtn', '#focuserStopBtn',
                        '#activeRecordStop', '#activeFocuserStop', '#activeStillCancel',
                        '#activePreviewStop', '#livePreviewStop', '#stillCancelBtn'):
            self.assertIn(stop_id, self.text)
        self.assertIn('min-height: 56px;', self.text)

        # Deep-red night preset and display-only live preview filter.
        self.assertIn(':root[data-theme="deep-red"]', self.text)
        self.assertIn('data-theme-choice="deep-red"', self.text)
        self.assertIn('id="previewRedFilterToggle"', self.text)
        self.assertIn(':root[data-preview-red="true"] .live-preview-stage img', self.text)
        self.assertIn("previewRedFilter: false", self.text)
        self.assertIn("root.setAttribute('data-preview-red'", self.text)
        self.assertIn("displaySettings.previewRedFilter = Boolean(previewRed.checked)", self.text)

        # Themed in-page confirmation replaces native confirm for destructive/motion actions.
        dialog_start = self.text.index('<div id="confirmDialog" class="confirm-dialog" hidden>')
        dialog_end = self.text.index('</div>', self.text.index('confirm-actions', dialog_start))
        dialog = self.text[dialog_start:dialog_end + len('</div>')]
        for needle in ('id="confirmTitle"', 'id="confirmMessage"',
                       'id="confirmCancelBtn"', 'id="confirmOkBtn"', 'role="dialog"',
                       'aria-modal="true"'):
            self.assertIn(needle, dialog)
        self.assertIn('function uiConfirm(message)', self.text)
        self.assertIn("if (confirmResolver) closeConfirm(false)", self.text)
        self.assertIn("if (event.key === 'Escape' && confirmResolver)", self.text)
        self.assertNotIn('window.confirm(', self.text)
        self.assertGreaterEqual(self.text.count('await uiConfirm('), 3)

        # Four-state stop notice, status glyphs and visible disabled reasons.
        self.assertIn('stop.phase === \'ready\'', self.text)
        self.assertIn("t('已确认停止')", self.text)
        self.assertIn('state.stopState.readyTimer = setTimeout(', self.text)
        self.assertIn('content: attr(data-symbol);', self.text)
        self.assertIn("if (kind === 'ok') return '✓';", self.text)
        self.assertIn("if (kind === 'moving') return '●';", self.text)
        self.assertIn("if (kind === 'pending' || kind === 'warn') return '◷';", self.text)
        self.assertIn("if (kind === 'alert') return '⚠';", self.text)
        self.assertIn("if (kind === 'bad') return '×';", self.text)
        self.assertIn('el.setAttribute(\'data-symbol\', pillSymbol(kind))', self.text)
        self.assertIn('id="stillDisabledReason"', self.text)
        self.assertIn('id="recordDisabledReason"', self.text)
        self.assertIn('id="gotoDisabledReason"', self.text)
        self.assertIn("stillReasonEl.textContent = stillReason", self.text)
        self.assertIn("recordReasonEl.textContent = recordReason", self.text)
        self.assertIn("gotoReasonEl.textContent = gotoReason", self.text)
        self.assertIn("start_unconfirmed: '启动未确认'", self.text)
        self.assertIn("recording.state === 'start_unconfirmed'", self.text)

    def test_batch6_header_wraps_cleanly_on_narrow_screens_and_deep_red_disabled_actions(self):
        # The 3-column desktop header (capture + status pills + actions) cannot fit
        # below the 760px single-column content width; it must wrap into clean rows
        # instead of letting the narrow middle column spill pills over its neighbors.
        self.assertIn('@media (max-width: 759px) {', self.text)
        block_start = self.text.index('@media (max-width: 759px) {')
        block_end = self.text.index('@media (max-width: 599px) {', block_start)
        block = self.text[block_start:block_end]
        for needle in ('.top-inner { display: flex; flex-wrap: wrap;',
                       '#captureBtn { order: 1; }',
                       '.top-right { order: 2; margin-left: auto;',
                       '.top-status { order: 3; flex: 1 1 100%; justify-content: center; }',
                       '.quick-nav, .toast, .stop-notice, .active-tasks { order: 4; flex: 1 1 100%; }'):
            self.assertIn(needle, block)
        # Deep-red night mode keeps disabled primary actions legible on their
        # colored backgrounds instead of painting dark --disabled text over them.
        self.assertIn(':root[data-theme="deep-red"] .capture-btn:disabled { color: var(--capture-fg); }',
                      self.text)
        self.assertIn(':root[data-theme="deep-red"] .stop-btn:disabled { color: var(--stop-fg); }',
                      self.text)

    def test_batch5_quick_nav_preview_focus_task_compression_and_presets(self):
        header_start = self.text.index('<header class="top">')
        header_end = self.text.index('</header>', header_start)
        header = self.text[header_start:header_end]
        for needle in ('id="quickNavToggle"', 'aria-controls="quickNav"',
                       'id="quickNav" class="quick-nav" aria-label="快捷跳转" hidden',
                       'data-quick-target="cameraCard"',
                       'data-quick-target=".area-mount"',
                       'data-quick-target="cameraControlsCard"',
                       'data-quick-target=".area-catalog"',
                       'data-quick-target="livePreviewCard"',
                       'data-quick-target="focuserCard"'):
            self.assertIn(needle, header)
        self.assertIn('function setQuickNavOpen(open)', self.text)
        jump = self.text[self.text.index('function jumpToQuickTarget(id)'):
                         self.text.index('  function renderStopNotice()', self.text.index('function jumpToQuickTarget(id)'))]
        self.assertIn("target.scrollIntoView({block: 'start'})", jump)
        self.assertIn('setQuickNavOpen(false)', jump)
        self.assertNotIn('cmd(', jump)
        self.assertNotIn('fetch(', jump)
        self.assertIn("$('quickNavToggle').addEventListener('click'", self.text)
        self.assertIn("event.key === 'Escape' && $('quickNav') && !$('quickNav').hidden", self.text)

        preview_start = self.text.index('<details class="card area-preview fold-card" id="livePreviewCard">')
        preview_end = self.text.index('</details>', preview_start)
        preview = self.text[preview_start:preview_end]
        for needle in ('id="previewFocus" class="preview-focus"', 'id="previewFocusSummary"',
                       'id="previewFocusName"', 'id="previewFocusState"',
                       'data-focus-delta="-100"', 'data-focus-delta="-10"',
                       'data-focus-delta="10"', 'data-focus-delta="100"',
                       'id="previewFocusStop"', 'id="previewFocusNote"'):
            self.assertIn(needle, preview)
        self.assertNotIn(' open', preview[:220])
        self.assertIn('function syncPreviewFocusControls()', self.text)
        self.assertIn('function previewFocusStep(delta)', self.text)
        self.assertIn('focuserSlowWarning: false', self.text)
        self.assertIn('const slowTimer = setTimeout(() => {', self.text)
        self.assertIn('调焦移动仍在等待 SharpCap 响应；若驱动 Move 阻塞，停止命令需等待 SharpCap 恢复。', self.text)
        self.assertIn('syncPreviewFocusControls();', self.text)
        self.assertIn("button.addEventListener('click', () => previewFocusStep(Number(button.dataset.focusDelta)))",
                      self.text)
        self.assertIn("$('previewFocusStop').addEventListener('click', stopFocuser)", self.text)
        step_fn = self.text[self.text.index('function previewFocusStep(delta)'):
                            self.text.index('function liveStackDriftText(', self.text.index('function previewFocusStep(delta)'))]
        self.assertIn("status.connected !== true", step_fn)
        self.assertIn("status.is_moving === true || status.move_pending === true", step_fn)
        self.assertIn("finite(status.position)", step_fn)
        self.assertIn('moveFocuserTo(target)', step_fn)
        for forbidden in ('focuser.connect', 'focuser.disconnect', 'focuser.select'):
            self.assertNotIn(forbidden, step_fn)

        for needle in ('id="activeSecondarySummary"', 'id="activeSecondaryText"',
                       'id="activeTasksToggle"', 'class="active-task secondary" id="activeStackTask"',
                       'class="active-task secondary" id="activePreviewTask"',
                       '.active-tasks.compressed .active-task.secondary { display: none; }',
                       'function activeSecondarySummaryText(',
                       'container.classList.toggle(\'compressed\', !state.activeTasksExpanded)',
                       "toggle.textContent = state.activeTasksExpanded ? t('收起') : t('展开')",
                       "$('activeTasksToggle').addEventListener('click'",
                       "state.activeTasksExpanded = !state.activeTasksExpanded"):
            self.assertIn(needle, self.text)
        self.assertIn('stopNotice', header)
        self.assertLess(header.index('id="stopNotice"'), header.index('id="activeTasks"'))

        sync = self.text[self.text.index('function syncParamUi(name) {'):
                         self.text.index('function renderParamControl(name, control, opened)')]
        self.assertIn('button.hidden = !inRange;', sync)
        self.assertIn('els.presets.hidden = !usable || visiblePresetCount === 0;', sync)
        self.assertIn('moreBtn.hidden = extraPresetCount === 0;', sync)
        self.assertIn('10, 50, 100, 250, 500, 1000, 2000, 5000, 10000', self.text)
        self.assertIn('min-height: 56px;', self.text)
        self.assertIn('#previewFocusStop,', self.text)


if __name__ == '__main__':
    unittest.main()
