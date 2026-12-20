import json
import os
import re
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from bridge import config
from scripts import launcher_i18n
from scripts.windows_launcher import LauncherBackend, read_token

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / 'bridge' / 'control_panel.html'


class PreferenceTests(unittest.TestCase):
    def test_default_is_english(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(config.load_ui_language(), 'en')
            self.assertEqual(config.normalize_ui_language(None), 'en')
            self.assertEqual(config.normalize_ui_language('fr-FR'), 'en')

    def test_aliases_normalize_to_supported_codes(self):
        self.assertEqual(config.canonical_ui_language('zh-Hans'), 'zh-CN')
        self.assertEqual(config.canonical_ui_language('zh_Hant_TW'), 'zh-TW')
        self.assertEqual(config.canonical_ui_language('en-US'), 'en')
        self.assertIsNone(config.canonical_ui_language('de'))

    def test_save_preserves_other_settings_and_round_trips(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {'LOCALAPPDATA': directory}):
                path = Path(config.settings_path())
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({'other': 7, 'ui_language': 'en'}),
                                encoding='utf-8')
                self.assertEqual(config.load_ui_language(), 'en')
                save_path = Path(config.settings_path())
                self.assertEqual(config.save_ui_language('zh-TW'), 'zh-TW')
                data = json.loads(save_path.read_text(encoding='utf-8'))
                self.assertEqual(data, {'other': 7, 'ui_language': 'zh-TW'})
                self.assertEqual(config.load_ui_language(), 'zh-TW')
                with self.assertRaises(ValueError):
                    config.save_ui_language('invalid')

    def test_invalid_file_value_falls_back_to_english(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {'LOCALAPPDATA': directory}):
                path = Path(config.settings_path())
                path.parent.mkdir(parents=True)
                path.write_text('{broken', encoding='utf-8')
                self.assertEqual(config.load_ui_language(), 'en')


class LauncherTranslationTests(unittest.TestCase):
    def test_dictionary_keys_match_between_languages(self):
        self.assertEqual(set(launcher_i18n.EN), set(launcher_i18n.TW))
        self.assertTrue(all(launcher_i18n.EN[k] for k in launcher_i18n.EN))
        self.assertTrue(all(launcher_i18n.TW[k] for k in launcher_i18n.TW))

    def test_interpolation_and_language_selection(self):
        key = '端口 {port} 被其它程序占用'
        self.assertEqual(launcher_i18n.translate('en', key, port=9000),
                         'Port 9000 is used by another program')
        self.assertIn('連接埠 9000', launcher_i18n.translate('zh-TW', key, port=9000))
        self.assertEqual(launcher_i18n.translate('zh-CN', key, port=9000),
                         '端口 9000 被其它程序占用')

    def test_backend_reports_messages_in_selected_language(self):
        def no_gateway(host, port, timeout):
            return False
        backend = LauncherBackend(root=ROOT, token='x' * 20, language='en',
                                  tcp_probe=no_gateway)
        self.assertIn('No Gateway is running', backend.shutdown_notice())
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {'LOCALAPPDATA': directory}):
                os.environ.pop('POCKETHC_TOKEN', None)
                self.assertIn('cannot read', read_token(language='en')[1].lower())
                self.assertIn('無法讀取', read_token(language='zh-TW')[1])
        backend.language = 'zh-TW'
        self.assertIn('目前沒有執行中的 Gateway', backend.shutdown_notice())

    def test_launcher_exposes_language_selector_and_shared_settings(self):
        source = (ROOT / 'scripts' / 'windows_launcher.py').read_text(encoding='utf-8')
        ui_source = (ROOT / 'scripts' / 'launcher_ui.py').read_text(encoding='utf-8')
        for needle in ('save_ui_language', 'load_ui_language', 'set_language',
                       'UI_LANGUAGE_NAMES'):
            self.assertIn(needle, source)
        for needle in ('language_button', 'language_menu_buttons',
                       "('zh-CN', 'zh-TW', 'en')", 'toggle_language_menu',
                       'choose_language'):
            self.assertIn(needle, ui_source)
        self.assertNotIn('settings_language_buttons', ui_source)
        self.assertIn('language_menu_open', source)

    def test_launcher_placeholders_match_and_core_copy_is_present(self):
        from string import Formatter
        formatter = Formatter()
        for key, en in launcher_i18n.EN.items():
            tw = launcher_i18n.TW[key]
            for text in (key, en, tw):
                fields = {name for _, name, _, _ in formatter.parse(text)
                          if name is not None}
                expected = {name for _, name, _, _ in formatter.parse(key)
                            if name is not None}
                self.assertEqual(fields, expected, (key, text))
        core = {
            '准备开始观测': ('Ready to observe?', '準備開始觀測'),
            '一键启动': ('Start', '一鍵啟動'),
            '正在准备观测': ('Getting ready', '正在準備觀測'),
            'SharpCap 已连接': ('SharpCap connected', 'SharpCap 已連線'),
            '本机控制': ('This PC', '本機控制'),
            '打开控制台': ('Open control panel', '開啟控制台'),
            '手机控制': ('Phone or tablet', '手機控制'),
            '扫码连接': ('Scan to connect', '掃碼連線'),
            '允许手机连接？': ('Allow mobile access?', '允許手機連線？'),
            '手机配对成功': ('Device paired', '手機配對成功'),
            '二维码已过期': ('QR code expired', 'QR Code 已過期'),
            '无法连接？': ("Can't connect?", '無法連線？'),
            '连接诊断': ('Connection details', '連線診斷'),
            '高级选项': ('Advanced', '進階選項'),
            '运行日志': ('Logs', '執行日誌'),
            '设置': ('Settings', '設定'),
        }
        for key, (en, tw) in core.items():
            self.assertEqual(launcher_i18n.translate('zh-CN', key), key)
            self.assertEqual(launcher_i18n.translate('en', key), en)
            self.assertEqual(launcher_i18n.translate('zh-TW', key), tw)


class ControlPageTranslationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = PAGE.read_text(encoding='utf-8')
        match = re.search(r'const CONTROL_I18N = (\{.*?\n  \});\n', cls.text, re.S)
        assert match, 'CONTROL_I18N table not found'
        # Object keys are quoted JSON strings; normalize the outer JS object.
        raw = match.group(1).replace("'en':", '"en":').replace("'zh-TW':", '"zh-TW":')
        cls.table = json.loads(raw)

    def test_dictionaries_have_matching_nonempty_keys(self):
        en = self.table['en']
        tw = self.table['zh-TW']
        self.assertEqual(set(en), set(tw))
        self.assertGreater(len(en), 120)
        self.assertTrue(all(en[k] and tw[k] for k in en))

    def test_static_markup_is_covered_by_translation_table(self):
        markup = re.sub(r'<script>.*?</script>', '', self.text, flags=re.S)
        markup = markup.split('<body>', 1)[1]
        text = re.sub(r'<option value="(?:zh-CN|zh-TW|en)">[^<]*</option>', '', markup)
        for item in re.findall(r'>([^<>]*[一-鿿][^<>]*)<', text):
            key = item.strip()
            if key:
                self.assertIn(key, self.table['en'], key)
        for attr in ('placeholder', 'aria-label', 'title'):
            for value in re.findall(attr + r'="([^"]+)"', markup):
                if re.search(r'[一-鿿]', value):
                    self.assertIn(value, self.table['en'], value)

    def test_page_has_selectors_shared_preference_and_language_boot(self):
        for needle in ('data-ui-language="zh-CN"', 'id="languageSelect"',
                       'id="languageSelectApp"', "'/api/ui-language'",
                       'applyLanguage', 'setInterval(checkUiLanguage, 2000)'):
            self.assertIn(needle, self.text)
        self.assertIn('<html lang="zh-CN" data-ui-language="zh-CN">', self.text)

    def test_reticule_toggle_translations_present(self):
        expected = {
            '十字准线': ('Crosshair', '十字準線'),
            '切换 SharpCap 十字准线': ('Toggle SharpCap crosshair', '切換 SharpCap 十字準線'),
            'SharpCap 十字准线不可用': ('SharpCap crosshair unavailable', 'SharpCap 十字準線不可用'),
            '已开启十字准线': ('Crosshair enabled', '已開啟十字準線'),
            '已关闭十字准线': ('Crosshair disabled', '已關閉十字準線'),
            '十字准线切换失败：{message}': ('Crosshair toggle failed: {message}', '十字準線切換失敗：{message}'),
        }
        for key, (en, tw) in expected.items():
            self.assertEqual(self.table['en'][key], en)
            self.assertEqual(self.table['zh-TW'][key], tw)

    def test_phase1_stop_notice_translations_present(self):
        keys = (
            '正在发送停止指令…',
            '正在等待底座确认停止…',
            '停止未确认：{detail}',
            '网络已断开，请检查底座',
            '底座设备已变化或无法匹配',
            '缺少设备身份信息，无法确认已停止',
            '底座仍在移动',
            '底座停止仍待确认',
            '底座未返回明确的停止结果',
            '停止请求超时',
            '底座未确认停止',
            '{label} 写入未确认：设备未返回读回值',
            '{label} 失败：{message}',
        )
        for key in keys:
            self.assertIn(key, self.table['en'])
            self.assertIn(key, self.table['zh-TW'])
            self.assertTrue(self.table['en'][key].strip())
            self.assertTrue(self.table['zh-TW'][key].strip())
        self.assertNotEqual(self.table['zh-TW']['底座停止返回：{message}'],
                            '底座停止返回：{message}')

    def test_short_catalog_placeholders_fit_mobile_row(self):
        key = '搜索 M42'
        self.assertEqual(self.table['en'][key], 'Search M42')
        self.assertEqual(self.table['zh-TW'][key], '搜尋 M42')

    def test_catalog_direct_list_and_altitude_translations_present(self):
        for key in ('直接选择列表', '刷新列表', '高度 {alt}°',
                    '高度 {alt}° · 低于 {min}°', '高度角不可用',
                    '低于 {min}° 的目标不可选',
                    '无法读取站点位置或恒星时，列表目标不可选',
                    '目标低于高度角阈值，不能选中'):
            self.assertIn(key, self.table['en'])
            self.assertIn(key, self.table['zh-TW'])
            self.assertTrue(self.table['en'][key].strip())
            self.assertTrue(self.table['zh-TW'][key].strip())

    def test_night_mode_translations_present(self):
        for key, en_value in (('红色夜视', 'Red night vision'),
                              ('整体亮度', 'Overall brightness'),
                              ('高对比度大按钮', 'High-contrast large buttons'),
                              ('紧凑模式', 'Compact mode'),
                              ('缩小按钮、方向键与滑块的触控区域，适合鼠标与高密度桌面',
                               'Reduce button, directional-pad and slider sizes for mouse and dense desktop use'),
                              ('默认使用手指友好的大触控尺寸；需要鼠标高密度操作时可开启紧凑模式。',
                               'Touch-first large controls are on by default; turn on Compact mode for denser mouse operation'),
                              ('显示与夜视', 'Display & night vision'),
                              ('夜视', 'Night')):
            self.assertEqual(self.table['en'].get(key), en_value)
            self.assertTrue(self.table['zh-TW'].get(key))

    def test_electric_focuser_translations_present(self):
        expected = {
            '电动调焦': ('Electric focuser', '電動調焦'),
            '调焦器': ('Focuser', '調焦器'),
            '当前位置': ('Current position', '目前位置'),
            '调焦器温度': ('Focuser temperature', '調焦器溫度'),
            '步进': ('Step', '步進'),
            '目标位置': ('Target position', '目標位置'),
            '移动': ('Move', '移動'),
            '停止调焦': ('Stop focuser', '停止調焦'),
            '未选择': ('Not selected', '未選擇'),
            '调焦器未连接': ('Focuser is not connected', '調焦器未連線'),
            '目标位置超出调焦器范围': (
                'Target position is outside the focuser range',
                '目標位置超出調焦器範圍'),
            '调焦移动已发送：{position}（等待读回确认）': (
                'Focuser move sent: {position} (waiting for readback)',
                '調焦移動已傳送：{position}（等待讀回確認）'),
            '调焦已停止：{position}': (
                'Focuser stop confirmed at {position}',
                '調焦已停止：{position}'),
            '停止调焦未确认，请检查调焦器状态': (
                'Focuser stop not confirmed; check the focuser state',
                '停止調焦未確認，請檢查調焦器狀態'),
            '未在 SharpCap 中选择电动调焦器；请在 SharpCap 中选择并连接（本页不提供选择、连接或断开）。': (
                'No electric focuser is selected in SharpCap; select and connect one in SharpCap (this page does not select, connect or disconnect focusers).',
                '未在 SharpCap 中選擇電動調焦器；請在 SharpCap 中選擇並連線（本頁不提供選擇、連線或斷開）。'),
        }
        for key, (en, tw) in expected.items():
            self.assertEqual(self.table['en'].get(key), en)
            self.assertEqual(self.table['zh-TW'].get(key), tw)

    def test_live_stacking_translations_present(self):
        expected = {
            '实时叠加': ('Live stacking', '即時疊加'),
            '叠加状态': ('Stacking state', '疊加狀態'),
            '已叠加帧数': ('Stacked frames', '已疊加幀數'),
            '暂停叠加': ('Pause stacking', '暫停疊加'),
            '继续叠加': ('Resume stacking', '繼續疊加'),
            '保存叠加（16 位）': ('Save stack (16-bit)', '儲存疊加（16 位元）'),
            '保存为所见画面': ('Save as viewed', '儲存為所見畫面'),
            '重置叠加': ('Reset stack', '重設疊加'),
            '叠加中 · {frames} 帧': ('Stacking · {frames} frames', '疊加中 · {frames} 幀'),
            '请先在 SharpCap 中开始 Live Stacking；TouchUI 不会启动或停止叠加。': (
                'Start Live Stacking in SharpCap first; TouchUI does not start or stop it.',
                '請先在 SharpCap 中開始 Live Stacking；TouchUI 不會啟動或停止疊加。'),
            '仅控制已在 SharpCap 中开启的实时叠加；不会启动或停止叠加，也不会更改 Tracking 或底座。': (
                'Controls only a live stack already started in SharpCap; it does not start or stop stacking, and never changes Tracking or the mount.',
                '僅控制已在 SharpCap 中開啟的即時疊加；不會啟動或停止疊加，也不會變更 Tracking 或底座。'),
            '叠加已保存：{file}': ('Stack saved: {file}', '疊加已儲存：{file}'),
        }
        for key, (en, tw) in expected.items():
            self.assertEqual(self.table['en'].get(key), en)
            self.assertEqual(self.table['zh-TW'].get(key), tw)

    def test_camera_selection_translations_present(self):
        expected = {
            '摄像头选择': ('Camera selection', '相機選擇'),
            '当前': ('Current', '目前'),
            '切换': ('Switch', '切換'),
            '未发现摄像头': ('No cameras found', '找不到相機'),
            '摄像头已切换：{name}': ('Camera selected: {name}', '相機已切換：{name}'),
            '摄像头切换失败：{message}': ('Camera switch failed: {message}', '相機切換失敗：{message}'),
        }
        for key, (en, tw) in expected.items():
            self.assertEqual(self.table['en'][key], en)
            self.assertEqual(self.table['zh-TW'][key], tw)
        for key in ('摄像头列表不可用', '摄像头列表读取失败：{message}',
                    '切换前请先停止实时预览、解析、标注、拍摄和底座运动。'):
            self.assertIn(key, self.table['en'])
            self.assertIn(key, self.table['zh-TW'])

    def test_single_column_camera_card_translations_present(self):
        self.assertEqual(self.table['en']['曝光与增益'], 'Exposure & gain')
        self.assertEqual(self.table['zh-TW']['曝光与增益'], '曝光與增益')
        self.assertEqual(self.table['en']['活跃任务'], 'Active tasks')
        self.assertEqual(self.table['zh-TW']['活跃任务'], '活躍任務')
        self.assertEqual(self.table['en']['保存叠加'], 'Save stack')
        self.assertEqual(self.table['zh-TW']['保存叠加'], '儲存疊加')

    def test_p2_display_and_mount_notice_translations_present(self):
        expected = {
            '宽屏多列（演示）': ('Wide multi-column (demo)', '寬螢幕多列（示範）'),
            '仅宽屏（≥1024px）可用；显式开启后以三列展示，默认关闭，不会按窗口宽度自动开启': (
                'Wide screens only (≥1024px). Turn on explicitly for a three-column demo; off by default and never enabled by window width.',
                '僅寬螢幕（≥1024px）可用；明確開啟後以三欄顯示，預設關閉，不會依視窗寬度自動開啟。'),
            '相机未连接，底座控制不可用；请先在 SharpCap 中连接相机': (
                'Camera is not connected; mount controls are unavailable. Connect the camera in SharpCap first.',
                '相機未連線，底座控制不可用；請先在 SharpCap 中連線相機。'),
        }
        for key, (en, tw) in expected.items():
            self.assertEqual(self.table['en'].get(key), en)
            self.assertEqual(self.table['zh-TW'].get(key), tw)

    def test_camera_format_and_zoom_translations_present(self):
        expected = {
            '显示与缩放': ('Display & zoom', '顯示與縮放'),
            '位深与保存格式': ('Bit depth & save format', '位深與儲存格式'),
            '位深 / 色彩空间': ('Bit depth / colour space', '位深 / 色彩空間'),
            '保存格式': ('Save format', '儲存格式'),
            '自动适应': ('Auto fit', '自動適應'),
            '缩放已设置：{value}': ('Zoom set: {value}', '縮放已設定：{value}'),
        }
        for key, (en, tw) in expected.items():
            self.assertEqual(self.table['en'][key], en)
            self.assertEqual(self.table['zh-TW'][key], tw)
        for key in ('位深已设置：{value}', '保存格式设置失败：{message}',
                    '缩放设置失败：{message}', 'SharpCap 缩放'):
            self.assertIn(key, self.table['en'])
            self.assertIn(key, self.table['zh-TW'])

    def test_mount_and_focuser_connection_translations_are_absent(self):
        for removed in ('底座连接', '连接底座', '断开底座',
                        'SharpCap 未选择底座',
                        '无法读取底座连接状态',
                        '仅支持连接 ASCOM / ASCOM Alpaca 底座',
                        '断开前请先关闭 Tracking（本页不会自动修改 Tracking）。',
                        '无法确认 Tracking 已关闭，不能断开。',
                        '无法确认底座已静止，不能断开。',
                        '底座正在运动或停止尚未确认；请先停止并确认空闲。',
                        '无法确认底座已完全断开，请检查 SharpCap。',
                        '正在请求 SharpCap 连接或断开底座…',
                        '连接底座？\n\n{mount}\n将请求 SharpCap 连接当前选中的底座。\n\n本页不会自动开启 Tracking、Park/Unpark、GoTo 或 Sync。',
                        '断开底座？\n\n{mount}\n将请求 SharpCap 断开当前选中的底座。\n\n本页不会自动停止移动或修改 Tracking；仅在 Tracking 已关闭且底座空闲时才能断开。',
                        '底座已连接：{name}', '底座已断开：{name}',
                        '底座连接请求已发送，等待 SharpCap 确认…',
                        '底座断开请求已发送，等待 SharpCap 确认…',
                        '请求已发送，但 SharpCap 尚未确认；请检查 SharpCap 中的底座连接状态。',
                        '底座连接失败：{message}', '底座断开失败：{message}',
                        '底座忙或正在运动；请先停止并确认空闲。',
                        '底座连接状态已变化，请刷新后重试。',
                        '连接 SharpCap 当前选中的底座',
                        '断开 SharpCap 当前选中的底座', '未命名底座',
                        '刷新底座列表', '底座列表不可用', '未发现底座',
                        '底座列表读取失败：{message}',
                        '连接调焦器', '断开调焦器'):
            self.assertNotIn(removed, self.table['en'], removed)
            self.assertNotIn(removed, self.table['zh-TW'], removed)
        for key in ('底座不可用', '已选底座', '未连接底座', '调焦器未连接；请在 SharpCap 中连接（本页不提供连接或断开）。'):
            self.assertIn(key, self.table['en'], key)
            self.assertIn(key, self.table['zh-TW'], key)

    def test_real_capture_and_recording_translations_present(self):
        expected = {
            '真实拍摄与录制': ('Real capture & recording', '真實拍攝與錄製'),
            '真实单帧': ('Raw still', '真實單幀'),
            '视频录制': ('Video recording', '影片錄製'),
            '拍摄真实单帧': ('Capture raw still', '拍攝真實單幀'),
            '开始录制': ('Start recording', '開始錄製'),
            '停止录制': ('Stop recording', '停止錄製'),
            '单帧采集中': ('Capturing still', '單幀採集中'),
            '录制中': ('Recording', '錄製中'),
            '停止中': ('Stopping', '停止中'),
            '已停止': ('Stopped', '已停止'),
            '真实单帧已保存：{path}（{size} 字节）': (
                'Raw still saved: {path} ({size} bytes)',
                '真實單幀已儲存：{path}（{size} 位元組）'),
            '录制已停止 · 文件：{path}': (
                'Recording stopped · File: {path}', '錄製已停止 · 檔案：{path}'),
            '停止请求已发送，等待 SharpCap 确认…': (
                'Stop requested; waiting for SharpCap confirmation…',
                '停止請求已傳送，等待 SharpCap 確認…'),
        }
        for key, (en, tw) in expected.items():
            self.assertEqual(self.table['en'][key], en)
            self.assertEqual(self.table['zh-TW'][key], tw)
        for key in ('最长时长（秒）', '空闲', '取消', '失败', '已保存',
                    '已取消', '正在取消', '未录制', '启动中',
                    '保存画面', '含显示拉伸', '已保存显示画面', '保存画面失败：{message}',
                    '原始拍摄', '尚未进行原始拍摄', '原始拍摄已保存：{path}（{size} 字节）',
                    '原始拍摄失败：{message}', '原始拍摄已取消；未保存文件', '原始拍摄已开始',
                    '原始帧采集中', '启动未确认',
                    '录制启动未确认，仍在等待 SharpCap 读回；可先停止录制',
                    '等待 SharpCap 读回；可先停止录制',
                    '深红夜视', '实时预览深红滤镜',
                    '仅改变浏览器内的预览颜色，不修改保存文件或 SharpCap 原始画面',
                    '请确认', '确认', '停底座', '停止底座移动和 GoTo', '停止底座移动 / GoTo',
                    '正在请求停止…', '正在等待设备确认停止…', '已确认停止',
                    '停止调焦未确认；请检查调焦器状态后重新确认停止。',
                    '请选择 PNG 或 FITS 输出格式后再进行原始拍摄',
                    '视频录制需要 AVI 或 SER 输出格式', '底座移动中，请先停止',
                    '跳转', '快捷跳转', '预览', '调焦', '快捷对焦', '电调焦', '展开',
                    '位置不可用', '叠加 {frames} 帧', '叠加已暂停',
                    '叠加已暂停 · {frames} 帧', '预览 {fps} fps', '预览启动中',
                    '移动中；未确认到达前不能连续累积移动。',
                    '调焦移动仍在等待 SharpCap 响应；若驱动 Move 阻塞，停止命令需等待 SharpCap 恢复。',
                    '调焦命令仍在等待 SharpCap 响应；若驱动阻塞，停止需等待 SharpCap 恢复',
                    '每次点击基于最新读回位置移动 ±10 / ±100 步；超出范围或状态未知时禁用。',
                    '输出格式未知', '未知错误', '未知路径',
                    '{format}：真实单帧将保存为原始帧；顶栏“拍摄”保存显示拉伸画面；开始录制时会自动切换到 AVI 或 SER。',
                    '{format}：用于真实视频录制；点“拍摄”或真实单帧时会自动切换到 PNG 或 FITS。',
                    '保存格式已切换为 {format}',
                    '当前相机没有可用的 PNG 或 FITS 保存格式',
                    '当前相机没有可用的 AVI 或 SER 保存格式',
                    '正在本机自动登录…',
                    '本机自动登录已失效，请输入启动器上显示的 6 位连接码。',
                    '当前输出格式不受支持；请选择 PNG、FITS、AVI 或 SER。',
                    '请选择 PNG 或 FITS 输出格式后再拍摄真实单帧',
                    '请选择 AVI 或 SER 输出格式后再开始录制',
                    '请输入 1 到 3600 秒的录制时长',
                    '当前输出格式不能使用顶栏“拍摄”；请切换到 PNG 或 FITS',
                    '录制中 · 剩余 {seconds}s · 帧数 {frames}',
                    '录制失败：{message}', '录制启动失败：{message}',
                    '录制停止失败：{message}', '真实单帧失败：{message}',
                    'SharpCap 正在采集（由 SharpCap 启动）'):
            self.assertIn(key, self.table['en'])
            self.assertIn(key, self.table['zh-TW'])
            self.assertTrue(self.table['en'][key].strip())
            self.assertTrue(self.table['zh-TW'][key].strip())
            self.assertNotEqual(self.table['en'][key], key)
            fields = set(re.findall(r'\{[^}]+\}', key))
            self.assertEqual(fields, set(re.findall(r'\{[^}]+\}', self.table['en'][key])), key)
            self.assertEqual(fields, set(re.findall(r'\{[^}]+\}', self.table['zh-TW'][key])), key)

    def test_scope_shortcut_and_thermal_translations_present(self):
        expected = {
            'SharpCap 目标名称': ('SharpCap target name', 'SharpCap 目標名稱'),
            '输入目标名称': ('Enter target name', '輸入目標名稱'),
            '使用所选目标': ('Use selected target', '使用所選目標'),
            '温度与制冷': ('Temperature & cooling', '溫度與製冷'),
            '传感器温度': ('Sensor temperature', '感測器溫度'),
            '制冷器': ('Cooler', '製冷器'),
            '制冷功率': ('Cooler power', '製冷功率'),
            '目标温度': ('Target temperature', '目標溫度'),
            'SharpCap 原生快捷项': ('SharpCap native shortcuts', 'SharpCap 原生快捷項目'),
            'SharpCap 夜视模式': ('SharpCap night mode', 'SharpCap 夜視模式'),
            '保持电脑唤醒': ('Keep computer awake', '保持電腦喚醒'),
            'SharpCap 原生实时画面': ('SharpCap native live view', 'SharpCap 原生即時畫面'),
            '恢复实时画面': ('Restore live view', '恢復即時畫面'),
            '不支持制冷': ('Cooling not supported', '不支援製冷'),
            '目标名称已设置：{name}': ('Target name set: {name}', '目標名稱已設定：{name}'),
            '目标温度已设置：{value}': ('Target temperature set: {value}', '目標溫度已設定：{value}'),
            '实时画面已恢复': ('Live view restored', '即時畫面已恢復'),
        }
        for key, (en, tw) in expected.items():
            self.assertEqual(self.table['en'][key], en)
            self.assertEqual(self.table['zh-TW'][key], tw)
        for key in ('当前相机不支持制冷；只读取温度，不会发送制冷指令。',
                    '当前驱动未提供可写的制冷开关；不会强行开启或关闭制冷。',
                    '当前相机未提供温度或制冷控件。',
                    '当前相机不支持该项制冷操作',
                    '目标名称不能包含路径或保留字符',
                    '目标名称写入未确认，当前读回：{name}',
                    '目标温度写入未确认，当前读回：{value}',
                    '制冷状态写入未确认，当前读回：{state}',
                    '实时画面恢复未确认，请检查 SharpCap',
                    '当前 SharpCap 版本不支持该快捷项',
                    '夜视模式仅切换 SharpCap 自身的界面；保持唤醒是 SharpCap 的系统设置；恢复实时画面不会更改 Tracking 或底座。'):
            self.assertIn(key, self.table['en'])
            self.assertIn(key, self.table['zh-TW'])
            self.assertTrue(self.table['en'][key].strip())
            self.assertTrue(self.table['zh-TW'][key].strip())
            fields = set(re.findall(r'\{[^}]+\}', key))
            self.assertEqual(fields, set(re.findall(r'\{[^}]+\}', self.table['en'][key])), key)
            self.assertEqual(fields, set(re.findall(r'\{[^}]+\}', self.table['zh-TW'][key])), key)

    def test_english_copy_avoids_chinese_in_dictionary(self):
        # Technical UI tokens may appear, but translated English values should be English.
        for key, value in self.table['en'].items():
            if re.search(r'[一-鿿]', value):
                self.fail('Chinese remains in English value for %r: %r' % (key, value))


class GatewayLanguageTests(unittest.TestCase):
    def setUp(self):
        from http.server import ThreadingHTTPServer
        from bridge.core import Router, Server
        from bridge.gateway import handler_for
        from bridge.mock import MockAdapter
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'LOCALAPPDATA': self.temp.name})
        self.env.start()
        self.bridge = Server(Router('local-test-token-123456', MockAdapter()), port=0).start()
        self.http = ThreadingHTTPServer(('127.0.0.1', 0),
                                        handler_for('local-test-token-123456', self.bridge.port))
        self.thread = __import__('threading').Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.base = 'http://127.0.0.1:%s' % self.http.server_port

    def tearDown(self):
        self.http.shutdown(); self.http.server_close(); self.thread.join(); self.bridge.stop()
        self.env.stop(); self.temp.cleanup()

    def request(self, path, payload=None, headers=None):
        data = None if payload is None else json.dumps(payload).encode('utf-8')
        request = urllib.request.Request(self.base + path, data=data, headers=headers or {})
        with urllib.request.urlopen(request) as response:
            return response.read().decode('utf-8')

    def test_default_served_page_is_english(self):
        body = self.request('/control')
        self.assertIn('<html lang="en" data-ui-language="en">', body)
        self.assertEqual(json.loads(self.request('/api/ui-language')),
                         {'language': 'en'})

    def test_post_saves_language_and_injects_it_on_next_load(self):
        result = json.loads(self.request('/api/ui-language', {'language': 'zh-CN'}))
        self.assertEqual(result, {'ok': True, 'language': 'zh-CN'})
        self.assertEqual(json.loads(self.request('/api/ui-language')), {'language': 'zh-CN'})
        body = self.request('/control')
        self.assertIn('<html lang="zh-CN" data-ui-language="zh-CN">', body)
        self.request('/api/ui-language', {'language': 'zh-TW'})
        self.assertIn('<html lang="zh-TW" data-ui-language="zh-TW">', self.request('/control'))
        self.request('/api/ui-language', {'language': 'en'})
        self.assertIn('<html lang="en" data-ui-language="en">', self.request('/control'))

    def test_invalid_and_cross_origin_writes_are_refused(self):
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.request('/api/ui-language', {'language': 'fr'})
        self.assertEqual(error.exception.code, 400)
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.request('/api/ui-language', {'language': 'en'},
                         {'Origin': 'http://evil.example'})
        self.assertEqual(error.exception.code, 403)
        self.assertEqual(json.loads(self.request('/api/ui-language')),
                         {'language': 'en'})


if __name__ == '__main__':
    unittest.main()
