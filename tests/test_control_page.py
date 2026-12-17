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

    def test_page_has_landscape_layout_and_theme_toggle(self):
        self.assertIn('id="themeBtn"', self.text)
        self.assertIn('data-theme="light"', self.text)
        self.assertIn('grid-template-columns: repeat(3, minmax(0, 1fr))', self.text)
        self.assertIn('@media (max-width: 999px)', self.text)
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
        self.assertIn('>拍摄<', header)
        self.assertIn('>停止<', header)
        self.assertIn('aria-label="停止移动和 GoTo"', header)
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
        features = self.text[self.text.index('<section class="card area-features">'):
                             self.text.index('<details class="card diag area-diag">')]
        self.assertIn('<button id="annotateBtn" class="btn primary"', features)
        self.assertLess(features.index('id="annotateBtn"'),
                        features.index('id="solveBtn"'))
        self.assertLess(self.text.index('class="card area-features"'),
                        self.text.index('class="card area-catalog"'))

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
                       "cmd('mount.status'", "mount.jog.rates",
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
                       'const pageSize = isDirectListKind'):
            self.assertIn(needle, self.text)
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
        header = self.text[self.text.index('<section class="card area-camera">'):
                           self.text.index('<details class="card area-binning')]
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
        for preset in ('10, 50, 100, 250, 500, 1000, 2000, 5000',
                       '0, 50, 100, 200, 300, 400, 600'):
            self.assertIn(preset, self.text)
        self.assertIn('preset-extra', self.text)
        self.assertIn('更多', self.text)

    def test_touch_layout_breakpoints_and_card_order(self):
        self.assertIn('grid-template-columns: minmax(0, 46fr) minmax(0, 54fr)', self.text)
        self.assertIn('.column { display: contents; }', self.text)
        for area in ('area-preview', 'area-mount', 'area-camera', 'area-catalog',
                     'area-features', 'area-display', 'area-binning', 'area-diag'):
            self.assertIn('.' + area + ' {', self.text)
        self.assertIn('<details class="card area-binning fold-card">', self.text)
        camera = self.text.index('class="card area-camera"')
        features = self.text.index('class="card area-features"')
        binning = self.text.index('class="card area-binning fold-card"')
        feature_column = self.text.index('<div class="column col-feature">')
        self.assertLess(camera, features)
        self.assertLess(features, binning)
        self.assertLess(features, feature_column)
        self.assertIn('.area-features { order: 4; grid-column: 1 / -1; }', self.text)
        self.assertIn('.area-catalog { order: 5; grid-column: 1 / -1; }', self.text)
        self.assertIn('.area-features { order: 4; }', self.text)
        self.assertIn('.area-catalog { order: 5; }', self.text)
        self.assertIn('@media (max-width: 599px)', self.text)
        self.assertIn('.layout { display: flex; flex-direction: column;', self.text)
        self.assertIn('.stretch-grid { grid-template-columns: 1fr; }', self.text)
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
        self.assertIn("const THEME_COLORS = { dark: '#070b12', light: '#eef4fa', red: '#030000' };",
                      self.text)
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
        start = self.text.index('@media (max-width: 999px)')
        end = self.text.index('@media (max-width: 599px)', start)
        self.assertIn('.mount-toolbar { grid-template-columns: 1fr; }', self.text[start:end])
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


if __name__ == '__main__':
    unittest.main()
