"""Offscreen Qt tests for user actions and asynchronous project binding."""
import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QCheckBox, QMainWindow, QPushButton, QScrollArea, QLabel
from PySide6.QtGui import QFontMetrics
from lc_packer import __version__
from lc_packer.app import default_settings, save_settings
from lc_packer.diagnostics import CheckResult, EnvironmentReport
from lc_packer.gui import PackerWindow
from lc_packer.compiler import CaptureCancelled


class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.window = PackerWindow(default_settings(), Path(self.temp.name) / "settings.json")
        self.addCleanup(self.window.close)

    def wait_done(self):
        deadline = time.monotonic() + 3
        while self.window.busy and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)
        self.app.processEvents()
        self.assertFalse(self.window.busy, "Qt worker did not finish")

    def test_real_qt_designer_form_contains_every_setting(self):
        self.assertIsInstance(self.window, QMainWindow)
        self.assertEqual(self.window.pages.count(), 5)
        self.assertEqual(set(self.window.edits), set(default_settings()))
        self.assertIn(__version__, self.window.required(QLabel, "sideHint").text())
        self.assertFalse(self.window.isVisible())

    def test_chinese_text_has_a_real_font_in_offscreen_render(self):
        self.assertTrue(QFontMetrics(self.window.font()).inFontUcs4(ord("测")))

    @unittest.skipUnless(os.name == "nt", "Windows path separator normalization")
    def test_template_inspection_accepts_qfiledialog_forward_slashes(self):
        self.window.edits["template"].setText("C:/templates/base.apk")
        self.window.handle_result("template", ("C:\\templates\\base.apk", SimpleNamespace(abis=("x86",))))
        self.assertEqual(self.window.required(QLabel, "templateSummary").text(), "x86")

    def test_small_window_keeps_form_fields_accessible_with_scrolling(self):
        self.window.resize(960, 660)
        self.window.show()
        self.app.processEvents()
        self.assertEqual(self.window.size().toTuple(), (960, 660))
        areas = self.window.findChildren(QScrollArea)
        self.assertEqual(len(areas), 3)
        package_scroll = self.window.required(QScrollArea, "packagePageScroll")
        self.assertGreater(package_scroll.verticalScrollBar().maximum(), 0)

    def test_direct_source_edit_invalidates_lc(self):
        self.window.edits["compiled"].setText("old.lc")
        self.window.edits["source"].setText("another.mqb")
        self.assertEqual(self.window.edits["compiled"].text(), "")

    def test_tools_page_has_no_resource_consent_or_warning(self):
        prompts = [item.text() for item in self.window.findChildren(QCheckBox)]
        prompts.append(self.window.required(QLabel, "runtimeHint").text())
        self.assertNotRegex("\n".join(prompts), r"UIP|ATC|自定义 UI|附件")

    def test_late_capture_result_is_discarded_for_changed_project(self):
        revision = self.window.source_revision
        self.window.edits["source"].setText("other.mqb")
        self.window.handle_result("capture", (revision, SimpleNamespace(path=Path("old.lc"), sha256="hash")))
        self.assertEqual(self.window.edits["compiled"].text(), "")

    def test_switching_assistants_cancels_capture_even_if_result_arrives_after_switch_back(self):
        self.window.edits["assistant"].setText("original/assistant.exe")
        self.window.edits["compiled"].setText("selected.lc")
        release = threading.Event()

        def capture(*args, **kwargs):
            release.wait(1)
            return SimpleNamespace(path=Path("late.lc"), sha256="hash")

        with patch("lc_packer.gui.capture_from_settings", side_effect=capture):
            self.window.capture_button.click()
            self.window.edits["assistant"].setText("纯净版/assistant.exe")
            self.window.edits["assistant"].setText("original/assistant.exe")
            release.set()
            self.wait_done()
        self.assertTrue(self.window.cancel.is_set())
        self.assertEqual(self.window.edits["compiled"].text(), "selected.lc")
        self.assertNotIn("late.lc", self.window.logs.toPlainText())
        self.assertRegex(self.window.logs.toPlainText(), r"助手.*重新.*捕获")

    def test_loading_another_assistant_during_capture_preserves_loaded_lc(self):
        config = Path(self.temp.name) / "clean.json"
        save_settings(config, {**self.window.settings(), "assistant": "纯净版/助手.exe", "compiled": "chosen.lc"})

        def capture(*args, **kwargs):
            kwargs["cancel_event"].wait(1)
            raise CaptureCancelled("cancelled")

        with patch("lc_packer.gui.capture_from_settings", side_effect=capture), \
             patch("lc_packer.gui.QFileDialog.getOpenFileName", return_value=(str(config), "")):
            self.window.capture_button.click()
            self.window.load_config()
            self.wait_done()
        self.assertTrue(self.window.cancel.is_set())
        self.assertEqual(self.window.edits["compiled"].text(), "chosen.lc")
        self.assertNotIn("失败", self.window.logs.toPlainText())
        self.assertIn("取消", self.window.status_label.text())

    def test_capture_hint_explains_waiting_for_path_and_identical_rewrites(self):
        hint = self.window.required(QLabel, "compileHint").text()
        self.assertRegex(hint, r"日志.*监听路径.*调试")
        self.assertRegex(hint, r"重新写入.*相同|相同.*重新写入")
        self.assertIn("自动填", hint)
        self.assertIn(".mq", hint)

    def finish_capture(self, source, name="new.lc"):
        result = SimpleNamespace(path=Path(name), sha256="hash", source_path=source)
        self.window.handle_result("capture", (self.window.source_revision, result))

    def test_capture_autofills_both_fields_and_tracks_next_project(self):
        for name in ("测试", "下一份"):
            source = Path(self.temp.name) / (name + ".mq")
            source.write_bytes(b"source")
            self.finish_capture(source, name + ".lc")
            self.assertEqual(self.window.settings()["source"], str(source))
            self.assertEqual(self.window.settings()["compiled"], name + ".lc")
            self.assertIn(str(source), self.window.logs.toPlainText())
        self.assertIn("自动填", self.window.logs.toPlainText())
        self.finish_capture(None)
        self.assertEqual(self.window.settings()["source"], "")
        self.assertEqual(self.window.settings()["compiled"], "new.lc")

    def test_unmatched_capture_survives_first_manual_selection_only(self):
        self.finish_capture(None)
        self.assertIn("选择", self.window.logs.toPlainText())
        with patch("lc_packer.gui.QFileDialog.getOpenFileName", return_value=("manual.mq", "")):
            self.window.choose("source")
        self.assertEqual(self.window.settings()["compiled"], "new.lc")
        self.window.edits["source"].setText("another.mq")
        self.assertEqual(self.window.settings()["compiled"], "")

    def test_manual_source_wins_and_different_mq_does_not_bind_new_lc(self):
        source = Path(self.temp.name) / "manual.mq"
        other = source.with_name("other.mq")
        for path in (source, other):
            path.touch()
        self.window.edits["source"].setText(str(source))
        self.finish_capture(source)
        self.assertEqual(self.window.settings()["compiled"], "new.lc")
        self.finish_capture(other, "unrelated.lc")
        self.assertEqual(self.window.settings()["source"], str(source))
        self.assertFalse(self.window.settings()["compiled"])
        self.assertIn("未绑定", self.window.logs.toPlainText())
        self.window.edits["source"].setText("archive.mqb")
        self.finish_capture(source)
        self.assertEqual(self.window.settings()["source"], "archive.mqb")
        self.assertEqual(self.window.settings()["compiled"], "new.lc")

    def test_manual_lc_change_invalidates_queued_mq_and_lc(self):
        revision = self.window.source_revision
        self.window.edits["compiled"].setText("chosen.lc")
        late = SimpleNamespace(path=Path("late.lc"), sha256="hash", source_path=Path("late.mq"))
        self.window.handle_result("capture", (revision, late))
        self.assertEqual(self.window.settings()["source"], "")
        self.assertEqual(self.window.settings()["compiled"], "chosen.lc")

    def test_real_capture_worker_fills_script_in_nested_directory_and_preserves_pair(self):
        root = Path(self.temp.name)
        source = root / "Script" / "子目录" / "自动.mq"
        source.parent.mkdir(parents=True)
        assistant = root / "助手.exe"
        assistant.touch()
        self.window.edits["assistant"].setText(str(assistant))
        self.window.edits["workspace"].setText(str(root))
        self.window.capture_button.click()
        try:
            deadline = time.monotonic() + 3
            while "监听路径" not in self.window.logs.toPlainText() and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
            self.assertIn("监听路径", self.window.logs.toPlainText())
            source.write_bytes(b"mock script")
            (root / "compile.lc").write_bytes(b"captured")
            self.wait_done()
        finally:
            if self.window.busy:
                self.window.cancel.set()
                self.wait_done()
        self.assertEqual(self.window.settings()["source"], str(source))
        lc = Path(self.window.settings()["compiled"])
        self.assertEqual(lc.read_bytes(), b"captured")
        self.window.save()
        with patch("lc_packer.gui.QFileDialog.getOpenFileName", return_value=(str(self.window.config_path), "")):
            self.window.load_config()
        self.assertEqual(self.window.settings()["compiled"], str(lc))
        self.finish_capture(source.with_name("next.mq"))
        self.assertEqual(self.window.settings()["source"], str(source))
        self.assertFalse(self.window.settings()["compiled"])

    def test_build_button_calls_shared_service_with_snapshot_and_secret(self):
        output = SimpleNamespace(path=Path("ready.apk"), compilation_mode="precompiled", warnings=())
        self.window.password.setText("private-secret")
        with patch("lc_packer.gui.build_from_settings", return_value=output) as build:
            self.window.build_button.click()
            self.wait_done()
        args, kwargs = build.call_args
        self.assertEqual(args[1], "private-secret")
        self.assertNotIn("allow_unverified_resources", kwargs)
        self.assertNotIn("private-secret", self.window.logs.toPlainText())
        self.assertIn("ready.apk", self.window.logs.toPlainText())

    def test_diagnostic_table_details_and_export_preserve_error(self):
        report = EnvironmentReport((CheckResult("java", "error", "Java", "exit 7: missing runtime", "选择 JDK 17", True, "C:/missing/java.exe"),))
        with patch("lc_packer.gui.check_environment", return_value=report):
            self.window.doctor()
            self.wait_done()
        self.assertEqual(self.window.checks.rowCount(), 1)
        self.window.checks.selectRow(0)
        self.assertIn("exit 7", self.window.details.toPlainText())
        target = Path(self.temp.name) / "report.json"
        self.window.write_report(target)
        self.assertIn("missing runtime", target.read_text(encoding="utf-8"))

    def test_capture_button_uses_shared_service_and_binds_result(self):
        result = SimpleNamespace(path=Path("new.lc"), sha256="fingerprint")
        with patch("lc_packer.gui.capture_from_settings", return_value=result) as capture:
            self.window.capture_button.click()
            self.wait_done()
        self.assertEqual(self.window.edits["compiled"].text(), "new.lc")
        self.assertIn("cancel_event", capture.call_args.kwargs)

    def test_save_config_excludes_passwords(self):
        self.window.password.setText("secret-store")
        self.window.key_password.setText("secret-key")
        self.window.save()
        self.assertNotIn("secret", self.window.config_path.read_text(encoding="utf-8"))

    def test_worker_redacts_original_password_even_after_field_changes(self):
        release = threading.Event()
        def fail(*args, **kwargs):
            release.wait(1)
            raise ValueError("failure private-old-password")
        self.window.password.setText("private-old-password")
        with patch("lc_packer.gui.build_from_settings", side_effect=fail):
            self.window.build_button.click()
            self.window.password.setText("different-password")
            release.set()
            self.wait_done()
        self.assertNotIn("private-old-password", self.window.logs.toPlainText())
        self.assertIn("REDACTED", self.window.logs.toPlainText())

    def test_close_requests_capture_cancel_and_keeps_thread_alive_until_done(self):
        def capture(*args, **kwargs):
            kwargs["cancel_event"].wait(1)
            raise CaptureCancelled("cancelled")
        with patch("lc_packer.gui.capture_from_settings", side_effect=capture):
            self.window.capture_button.click()
            self.assertFalse(self.window.close())
            self.assertTrue(self.window.cancel.is_set())
            self.wait_done()
        self.assertTrue(self.window.close())

    def test_new_key_button_calls_shared_creation_service(self):
        target = str(Path(self.temp.name) / "new.p12")
        self.window.password.setText("new-key-password")
        with patch("lc_packer.gui.QFileDialog.getSaveFileName", return_value=(target, "")), patch("lc_packer.gui.create_keystore", return_value=Path(target)) as create:
            self.window.required(QPushButton, "newKeyButton").click()
            self.wait_done()
        self.assertEqual(create.call_args.args[0]["keystore"], target)
        self.assertEqual(create.call_args.args[1], "new-key-password")

    def test_report_is_marked_stale_after_configuration_edit(self):
        report = EnvironmentReport((CheckResult("java", "pass", "Java", "ok", "", True),))
        self.window.handle_result("report", (self.window.settings_revision, report))
        self.window.edits["java"].setText("changed.exe")
        target = Path(self.temp.name) / "stale.json"
        self.window.write_report(target)
        import json
        self.assertFalse(json.loads(target.read_text(encoding="utf-8"))["configuration_current"])
        self.assertIn("配置已变化", self.window.summary_label.text())
