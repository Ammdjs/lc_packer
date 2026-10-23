"""The visible 4.6 choice distinguishes publishing state from runtime support."""
import json
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QLabel

from lc_packer import app, gui
from lc_packer.diagnostics import CheckResult, EnvironmentReport
from lc_packer.templates import TemplateInfo


class V46GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = Path(self.temp.name) / 'settings.json'
        rows = list(gui.load_templates())
        rows = [item for item in rows if item.get('runtime_profile') != 'assistant-4.6-eflc'
                and item['format'] != 'eflc']
        rows.append({'id': 'assistant-46-test', 'label': '助手 4.6 模板', 'file': 'assistant-46-test.apk',
                     'verified': False, 'format': 'eflc', 'abis': ['arm64-v8a'],
                     'runtime_profile': 'assistant-4.6-eflc',
                     'description': '待配置发布信息/设备未实测'})
        self.rows = rows
        with patch('lc_packer.gui.load_templates', return_value=tuple(rows)):
            self.window = gui.PackerWindow(app.default_settings(), self.config)
        self.addCleanup(self.window.close)

    def test_46_choice_shows_publication_state_and_keeps_default_source_and_external_path(self):
        self.assertEqual(self.window.template_combo.currentData(), 'root-510')
        self.window.edits['source'].setText('D:/projects/我自己的脚本.mq')
        self.window.edits['template'].setText('D:/external/custom.apk')
        with patch('lc_packer.gui.template_path', return_value=Path('D:/bundled/assistant-46-test.apk')):
            self.window.template_combo.setCurrentIndex(len(self.rows) - 1)
        self.assertEqual(self.window.settings()['source'], 'D:/projects/我自己的脚本.mq')
        self.assertEqual(Path(self.window.settings()['template']), Path('D:/bundled/assistant-46-test.apk'))
        # Selecting an explicit row is the user's existing apply action; a source
        # edit must never silently choose this candidate again.
        self.window.edits['template'].setText('D:/external/custom.apk')
        self.window.edits['source'].setText('D:/projects/changed.mq')
        self.assertEqual(self.window.settings()['template'], 'D:/external/custom.apk')
        self.assertEqual(self.window.template_combo.currentIndex(), -1)
        self.assertIn('待配置发布信息', self.window.template_combo.itemText(len(self.rows) - 1))
        self.assertIn('设备未实测', self.window.template_combo.itemText(len(self.rows) - 1))
        self.assertEqual(self.window.pages.count(), 5)
        self.assertEqual(len(self.window.edits), 21)

    def test_inspection_summary_identifies_46_and_leaves_publication_and_device_validation_open(self):
        path = self.window.settings()['template']
        template = TemplateInfo(Path(path), ('arm64-v8a',), ('assets/script.lc',), b'',
                                runtime_profile='assistant-4.6-eflc', template_sha256='a' * 64)
        self.window.handle_result('template', (path, template))
        summary = self.window.required(QLabel, 'templateSummary').text()
        self.assertIn('4.6', summary)
        self.assertIn('EFLC', summary.upper())
        self.assertIn('发布信息', summary)
        self.assertIn('设备未实测', summary)
        self.assertNotIn('已支持运行', summary)

    def test_publication_failure_is_visible_and_survives_report_export(self):
        item = CheckResult('publication', 'error', '发布信息', '待配置发布信息：AppID 仍为占位符。',
                           '请提供合法的发布模板。', True)
        report = EnvironmentReport((item,))
        self.window.handle_result('report', (self.window.settings_revision, report))
        self.assertEqual(self.window.checks.item(0, 1).text(), '发布信息')
        self.assertIn('待配置发布信息', self.window.details.toPlainText())
        self.assertIn('未具备', self.window.summary_label.text())
        path = Path(self.temp.name) / 'report.json'
        self.window.write_report(path)
        exported = json.loads(path.read_text(encoding='utf-8'))
        self.assertFalse(exported['build_ready'])
        self.assertEqual(exported['items'][0]['key'], 'publication')
        self.assertTrue(exported['items'][0]['blocking'])


if __name__ == '__main__':
    unittest.main()
