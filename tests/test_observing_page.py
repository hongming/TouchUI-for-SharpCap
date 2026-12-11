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
