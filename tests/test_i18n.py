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
