"""Static regression checks for the /observing page lifecycle contract."""
import unittest
from pathlib import Path

PAGE = Path(__file__).resolve().parents[1] / 'bridge' / 'observing_panel.html'


class ObservingPageContractTests(unittest.TestCase):
    def setUp(self):
        self.text = PAGE.read_text(encoding='utf-8')

    def test_page_frontend_has_command_timeout(self):
        self.assertIn('AbortController', self.text)
        self.assertIn("请求超时：Gateway 无响应", self.text)

    def test_background_page_detaches_without_stopping_shared_session(self):
        start = self.text.index("document.addEventListener('visibilitychange'")
        end = self.text.index('window.addEventListener(\'offline\'', start)
        block = self.text[start:end]
        self.assertIn('detachPreview(', block)
        self.assertNotIn('stopPreview(true)', block)
        self.assertNotIn('preview.session.stop', block)

    def test_goto_surfaces_altitude_preflight_errors(self):
        start = self.text.index('async function gotoSelectedTarget()')
        end = self.text.index('function pollGoto(', start)
        block = self.text[start:end]
        self.assertIn("'below_horizon'", block)
        self.assertIn("'site_unavailable'", block)
        self.assertIn('目标高度角低于安全限位，已拒绝 GoTo', block)
        self.assertIn('无法读取底座站点位置或恒星时，已拒绝 GoTo', block)

    def test_solar_system_search_and_dynamic_goto_refresh(self):
        self.assertIn('value="solar-system"', self.text)
        self.assertIn('太阳系（SharpCap）', self.text)
        self.assertIn('搜索 M42、NGC 7000、Vega、HR…', self.text)
        self.assertNotIn('Hipparcos', self.text)
        self.assertIn('async function queryCatalogSearch(', self.text)
        self.assertIn("kinds: ['solar-system']", self.text)
        start = self.text.index('async function gotoSelectedTarget()')
        end = self.text.index('function pollGoto(', start)
        block = self.text[start:end]
        self.assertIn("cmdRetryRead('catalog.query', {id: target.id, kinds: ['solar-system'], limit: 1}, 2)", block)
        self.assertIn('dynamic_refresh_failed', block)
        self.assertLess(block.index("cmdRetryRead('catalog.query'"),
                        block.index("cmd('mount.goto'"))
        self.assertIn('position_time_utc', block)
        self.assertIn('动态 · 计算于', self.text)

    def test_direct_messier_and_solar_lists_gate_selection_by_altitude(self):
        for needle in ("function isDirectListKind(", 'function syncCatalogKindUi()',
                       'with_altitude: true', "limit: 200, kinds: ['messier']",
                       "q: '', limit: 100, kinds: ['solar-system']",
                       "limit: 20000, kinds: [kind], with_altitude: true",
                       'function catalogTargetName(',
                       "['messier', 'deep-sky', 'star', 'solar-system']",
                       'function targetAltitudeBlocked(', 'above_min_altitude !== true',
                       'button.disabled = true', 'id="catalogVisibility"',
                       '目标低于高度角阈值，不能选中', '低于 '):
            self.assertIn(needle, self.text)
        query = self.text[self.text.index('async function queryCatalogSearch('):
                          self.text.index('async function catalogSearch()')]
        self.assertIn("{limit: 200, kinds: ['messier'], with_altitude: true}", query)
        self.assertIn("{q: '', limit: 100, kinds: ['solar-system'], with_altitude: true}", query)
        self.assertIn("{q: '', limit: 20000, kinds: [kind], with_altitude: true}", query)
        start = self.text.index("$('catalogKind').addEventListener('change'")
        end = self.text.index("const viewport = $('viewport');", start)
        block = self.text[start:end]
        self.assertIn('syncCatalogKindUi()', block)
        self.assertLess(block.index('syncCatalogKindUi()'),
                        block.index("if (isDirectListKind($('catalogKind').value)) catalogSearch()"))
        show = self.text[self.text.index('function showTarget(target)'):
                         self.text.index('function isDirectListKind(')]
        self.assertIn('if (targetAltitudeBlocked(target))', show)
        render = self.text[self.text.index('function renderCatalog(result)'):
                           self.text.index('function addDiag(line)')]
        self.assertIn('const blocked = targetAltitudeBlocked(target);', render)
        self.assertIn('if (blocked) {', render)
        self.assertIn('button.disabled = true;', render)
        self.assertIn("if (blocked) return;", render)

    def test_mount_verification_rows_sit_at_bottom_of_mount_card(self):
        start = self.text.index('<section id="panel-mount"')
        end = self.text.index('</section>', start)
        card = self.text[start:end]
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
        self.assertNotIn('<input id="mountSite"', self.text.lower())
        mount_start = self.text.index('function renderMount(')
        render_block = self.text[mount_start:mount_start + 12000]
        self.assertIn('renderMountSite(snapshot.site)', render_block)
        self.assertIn('renderMountSite(null)', render_block)

    def test_live_view_optimizations_present(self):
        self.assertIn('X-Frame-Age', self.text)
        self.assertIn('A heartbeat repeats the same publish sequence', self.text)
        self.assertIn('X-Heartbeat', self.text)
        for needle in ('X-Source-State', 'X-Source-Age', 'X-Source-Quality',
                       'X-Stale-After', 'X-Publish-Delay', 'X-Exposure-Ms', 'X-Exposure-Known',
                       'sourceStateNotice', '新帧身份不可确认', '相机新帧已停滞',
                       '曝光参数未知', 'observedSourceFps',
                       'clientImageAgeMs'):
            self.assertIn(needle, self.text)
        self.assertIn('X-Source-Sequence', self.text)
        self.assertIn('X-Presentation-Sequence', self.text)
        self.assertIn('X-New-Frame', self.text)
        self.assertIn('state.sourceStamps', self.text)
        self.assertIn('观察源帧 ${stats.observedSourceFps.toFixed(1)} fps', self.text)
        self.assertIn('发布 ${stats.publishFps.toFixed(1)} fps', self.text)
        self.assertNotIn('采集 ${stats.sourceFps.toFixed(1)} fps', self.text)
        self.assertIn('state.overlayLastAt', self.text)
        self.assertIn('max_edge: 1280', self.text)
        self.assertIn('window.__liveStats', self.text)

    def test_explicit_viewing_modes_and_full_resolution_still(self):
        self.assertIn('id="modeSmooth"', self.text)
        self.assertIn('id="modeHd"', self.text)
        self.assertIn("switchViewingMode('smooth')", self.text)
        self.assertIn("switchViewingMode('hd')", self.text)
        self.assertIn("cmd('camera.mode.start', {request_id: requestId, mode}", self.text)
        self.assertIn("cmd('camera.mode.status', {request_id: requestId}", self.text)
        self.assertIn("cmd('camera.mode.confirm'", self.text)
        self.assertIn('waitModeTask', self.text)
        self.assertIn('waitModeFrame', self.text)
        self.assertIn('modeTargetMatches', self.text)
        mode_start = self.text.index('async function switchViewingMode(mode)')
        mode_end = self.text.index('function stillGeometryMatches(still)', mode_start)
        self.assertNotIn("camera.set", self.text[mode_start:mode_end])
        self.assertIn('模式切换未完成', self.text)
        self.assertIn('camera.capture_area', self.text)
        self.assertIn('invalidateCalibration(`采集 Binning 已改变', self.text)
        self.assertIn("fetch('/api/preview/still'", self.text)
        self.assertIn('X-Still-Meta', self.text)
        self.assertIn('full_resolution', self.text)
        self.assertIn('返回实时', self.text)
        self.assertIn('正在绑定静帧标签', self.text)
        self.assertIn('采集 Binning', self.text)
        self.assertIn('非实时', self.text)
        self.assertIn('state.switchSeq', self.text)
        self.assertIn('previewStreamGeneration', self.text)
        self.assertIn('state.identifyJob || state.switching || state.stillBusy || state.calibrating', self.text)
        self.assertIn('state.stillAbort', self.text)
        self.assertIn("error.code === 'cancelled'", self.text)
        self.assertIn('trackAbandonedMode', self.text)
        self.assertIn('state.modeTaskRequest', self.text)

    def test_first_preview_start_is_stated_bounded_and_diagnosable(self):
        for needle in ('startPending', 'previewFirstFrameAt', 'startError',
                       '正在启动预览会话', '等待首帧', 'start_request', 'start_response',
                       'start_error', 'stream_open', 'stream_first_frame', 'stream_failed',
                       "error.code === 'first_frame_timeout'", 'error.waitedMs',
                       'error.producerError', '预览启动失败'):
            self.assertIn(needle, self.text)
        self.assertIn('window.__previewEvents', self.text)
        start = self.text.index('function previewEvent(')
        end = self.text.index('function authLost(', start)
        self.assertNotIn('token', self.text[start:end])

    def test_stale_session_poll_cannot_stop_a_new_preview(self):
        self.assertIn('sessionGen: 0', self.text)
        self.assertIn('state.sessionGen += 1', self.text)
        self.assertIn('const pollGen = state.sessionGen;', self.text)
        self.assertIn('pollGen === state.sessionGen', self.text)
        self.assertIn('idle_confirm', self.text)
        # one reconfigure poll is not a disconnect
        self.assertIn('state.cameraDownPolls >= 2', self.text)
        # a terminal start/stream failure is not overwritten by a status poll
        self.assertIn('!state.startPending && !state.startError', self.text)

    def test_still_binding_has_explicit_bounded_states(self):
        self.assertIn('stillGen', self.text)
        self.assertIn('stillBinding', self.text)
        for state_name in ("'binding'", "'done'", "'failed'", "'no_calibration'"):
            self.assertIn(state_name, self.text)
        self.assertIn('setStillBinding', self.text)
        self.assertIn('const deadline = Date.now() + 45000;', self.text)
        self.assertIn('gen === state.stillGen', self.text)
        self.assertNotIn('后台重解', self.text)
        start = self.text.index('async function showStill(')
        end = self.text.index('function renderSession(', start)
        block = self.text[start:end]
        self.assertNotIn('annotation.identify.start', block)
        self.assertNotIn('mount.goto', block)
        self.assertNotIn('mount.sync', block)
        # a still binding failure keeps the image but hides labels
        self.assertIn('标签绑定未完成', block)
        self.assertIn('clearLabels()', block)

    def test_new_identify_hides_old_labels_before_starting(self):
        start = self.text.index('async function identify()')
        end = self.text.index('async function pollIdentify()', start)
        block = self.text[start:end]
        self.assertLess(block.index('invalidateCalibration('),
                        block.index("annotation.identify.start"))
        self.assertIn('frameNotice', self.text)
        self.assertIn('client_id: state.clientId', self.text)


    def test_disconnected_jog_never_reports_not_moving(self):
        self.assertIn('setJogPending', self.text)
        for needle in ('停止待确认', 'stop_pending', 'last_stop_error',
                       '重连底座后自动归零'):
            self.assertIn(needle, self.text)
        start = self.text.index('if (!selected) {')
        end = self.text.index('const identity = (snapshot', start)
        block = self.text[start:end]
        self.assertIn('const owed', block)
        self.assertIn('setJogPending(owed)', block)
        self.assertLess(block.index('setJogPending(owed)'),
                        block.index("$('jogState').textContent = '未移动';"))

    def test_pending_jog_blocks_new_motion_until_axis_cancel(self):
        start = self.text.index('async function startJog(')
        end = self.text.index('async function refreshMountUntilSettled(', start)
        block = self.text[start:end]
        self.assertIn('停止尚未确认', block)
        self.assertIn("error.code === 'jog_stop_pending'", block)


    def test_stop_and_camera_disconnect_discard_inflight_overlay(self):
        stop = self.text.index('async function stopPreview(')
        stop_end = self.text.index('async function masterStop(', stop)
        stop_block = self.text[stop:stop_end]
        self.assertIn('state.overlaySeq += 1', stop_block)
        self.assertIn('state.overlayInFlight = false', stop_block)

        camera = self.text.index('if (!opened) {')
        camera_end = self.text.index('const controls = camera.controls', camera)
        camera_block = self.text[camera:camera_end]
        self.assertLess(camera_block.index('state.overlaySeq += 1'),
                        camera_block.index('clearLabels()'))

        invalidate = self.text.index('function invalidateCalibration(message)')
        invalidate_end = self.text.index('function clearLabels()', invalidate)
        invalidate_block = self.text[invalidate:invalidate_end]
        self.assertIn('state.overlaySeq += 1', invalidate_block)


    def test_session_end_message_uses_last_known_expiry(self):
        self.assertIn('function sessionEndedDetail', self.text)
        self.assertIn('预览会话已到期；请重新开始', self.text)
        self.assertIn('预览帧数已用完；请重新开始', self.text)
        self.assertIn('sessionEndedDetail(ended)', self.text)
        start = self.text.index('function sessionEndedDetail')
        end = self.text.index('async function previewStreamFailed', start)
        block = self.text[start:end]
        self.assertIn('previous.expires_utc', block)
        self.assertIn('Date.now()', block)

    def test_page_has_centered_status_and_shared_theme_toggle(self):
        self.assertIn('id="themeBtn"', self.text)
        self.assertIn('data-theme="light"', self.text)
        self.assertIn('grid-template-columns:minmax(0,1fr) auto minmax(0,1fr)', self.text)
        self.assertIn('justify-content:center', self.text)
        self.assertNotIn('class="brand"', self.text)
        self.assertNotIn('ScopeSidecar', self.text)
        storage_lines = [line for line in self.text.splitlines() if 'localStorage.' in line]
        self.assertTrue(storage_lines)
        for line in storage_lines:
            self.assertNotIn('token', line.lower())

    def test_sharpcap_features_are_wired_with_mount_safety(self):
        for needle in ("cmd('sharpcap.annotation.start'", "cmd('sharpcap.annotation.stop'",
                       "cmd('sharpcap.annotation.status'", "cmd('mount.sync'",
                       "cmd('mount.goto'", 'id="sharpcapSolveBtn"',
                       'id="sharpcapAnnotateBtn"', 'id="sharpcapSyncBtn"',
                       'id="sharpcapGotoBtn"'):
            self.assertIn(needle, self.text)
        annotate = self.text.index('async function annotateSharpcap()')
        annotate_end = self.text.index('function pollSharpcapAnnotation()', annotate)
        block = self.text[annotate:annotate_end]
        self.assertIn('state.sharpcap.active === true', block)
        self.assertIn("cmd('sharpcap.annotation.stop'", block)
        self.assertIn('await runSharpcapSolve()', block)
        self.assertLess(block.index('await runSharpcapSolve()'),
                        block.index("cmd('sharpcap.annotation.start'"))
        self.assertIn('window.confirm', self.text)
        start = self.text.index('async function gotoSelectedTarget()')
        end = self.text.index('function pollGoto(', start)
        goto_block = self.text[start:end]
        self.assertNotIn('window.confirm', goto_block)
        self.assertIn('请先开启 Tracking 再 GoTo', goto_block)
        self.assertIn('mountState.tracking', goto_block)
        self.assertLess(goto_block.index('mountState.tracking'),
                        goto_block.index("cmd('mount.goto'"))
        self.assertIn('Tracking=true', self.text)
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

    def test_stretch_labels_use_familiar_names(self):
        for label in ('>黑点<', '>中间调<', '>白点<'):
            self.assertIn(label, self.text)
        for old in ('>黑场<', '>中场<', '>白场<'):
            self.assertNotIn(old, self.text)

    def test_side_panel_scrolls_without_stretching_the_page(self):
        self.assertIn('position:sticky', self.text)
        self.assertIn('max-height:calc(100vh - 100px)', self.text)
        self.assertIn('overflow-y:auto', self.text)
        self.assertIn('class="stretch-grid"', self.text)

    def test_accepts_six_digit_short_code_or_full_token(self):
        self.assertIn('6 位数字短码或完整 token', self.text)
        self.assertIn(r'/^\d{6}$/.test(value)', self.text)
        self.assertIn('value.length < 16', self.text)


if __name__ == '__main__':
    unittest.main()


class ReconnectPageContractTests(unittest.TestCase):
    """The page must treat a lost source as non-live and never self-restart."""

    def setUp(self):
        self.text = PAGE.read_text(encoding='utf-8')

    def test_every_live_start_carries_an_explicit_trigger(self):
        self.assertIn("startPreview('button')", self.text)
        self.assertIn("startPreview('mode_failure')", self.text)
        self.assertIn("startPreview('mode_switch')", self.text)
        self.assertIn("startPreview('back_to_live')", self.text)
        self.assertIn('trigger', self.text)
        self.assertIn("previewEvent('start_request', {trigger})", self.text)
        # A raw event object must never reach the trigger field.
        self.assertNotIn("addEventListener('click', startPreview)", self.text)
        self.assertNotIn('startPreview()', self.text)

    def test_sustained_stall_stops_and_requires_an_explicit_start(self):
        start = self.text.index('  function updateSourceNotice(meta) {')
        end = self.text.index('  function markFrameStopped(', start)
        block = self.text[start:end]
        self.assertIn("source === 'stalled'", block)
        self.assertIn('clearLabels();', block)
        self.assertIn('previewEvent(\'source_lost\'', block)
        self.assertIn('state.identifyJob || state.switching || state.stillBusy || state.calibrating', block)
        self.assertIn('if (!busy && !grace && !state.sourceStopPending && overdue >= 2000)', block)
        self.assertIn('state.stallGraceUntil = Date.now() + 15000', self.text)
        self.assertIn('const overdue = ageMs - staleAfter;', block)
        self.assertIn("stopPreview(true, '相机新帧中断", block)
        self.assertNotIn('startPreview(', block)

    def test_header_pill_reports_observed_loss_not_retained_object(self):
        self.assertIn('function renderConnectionPill(opened)', self.text)
        self.assertIn("state.connectionLost", self.text)
        self.assertIn("'相机无新帧 · 需重新开始'", self.text)
        start = self.text.index('  function updateSourceNotice(meta) {')
        end = self.text.index('  function markFrameStopped(', start)
        block = self.text[start:end]
        self.assertIn('state.connectionLost = true', block)
        self.assertIn('renderConnectionPill(', block)
        # Only an explicit start clears it.
        self.assertIn('state.connectionLost = false', self.text)
        reset = self.text.index('state.sourceLostAt = null; state.sourceStopPending = false; state.connectionLost = false;')
        self.assertLess(self.text.index('async function startPreview('), reset)

    def test_reconnect_errors_are_reported_as_non_live(self):
        self.assertIn('camera_reconnected', self.text)
        self.assertIn('camera_disconnected', self.text)
        self.assertIn('相机已断开或重新连接', self.text)
        self.assertIn('device_open', self.text)
