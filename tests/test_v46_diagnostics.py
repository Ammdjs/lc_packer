"""Profile-aware diagnostics distinguish EFLC layout from publication readiness."""
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from lc_packer.diagnostics import EnvironmentConfig, check_environment


V46 = 'assistant-4.6-eflc'


def publication_dump(appid='123456789', appinfo='SYNTHETIC-PUBLICATION-INFO', version='SYNTHETIC-4.6'):
    return '\n'.join(
        f'        resource 0x7f10013{index} com.example:string/{name}: t=0x03 d=0x000000dc (s=0x0008 r=0x00)\n'
        f'          (string8) "{value}"'
        for index, (name, value) in enumerate((('elfin_appid', appid), ('elfin_appinfo', appinfo),
                                               ('pay_vsersion', version))))


class V46DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ('java.exe', 'keytool.exe', 'aapt.exe', 'zipalign.exe', 'assistant.exe', 'store.jks'):
            (self.root / name).write_bytes(b'fixture')
        for name in ('apktool.jar', 'apksigner.jar'):
            with zipfile.ZipFile(self.root / name, 'w') as archive:
                archive.writestr('META-INF/MANIFEST.MF', 'Manifest-Version: 1.0\n')
        self.template = self.root / 'template.apk'
        self.make_template()
        self.compiled = self.root / 'input.lc'
        self.compiled.write_bytes(b'eflc-compiled-payload')
        self.config = EnvironmentConfig(
            java=self.root / 'java.exe', apktool=self.root / 'apktool.jar', aapt=self.root / 'aapt.exe',
            zipalign=self.root / 'zipalign.exe', apksigner=self.root / 'apksigner.jar',
            assistant=self.root / 'assistant.exe', template=self.template, compiled=self.compiled,
            keystore=self.root / 'store.jks', alias='release', store_password='secret-password',
            workspace=self.root, output=self.root / 'output.apk')
        self.dump = publication_dump()
        self.dump_error = None
        self.commands = []
        self.staged_paths = []
        self.addCleanup(patch.stopall)
        patch('lc_packer.templates.classify_runtime', return_value=V46).start()
        patch('lc_packer.diagnostics._assistant_version', return_value='4.6.0.403389').start()
        patch('lc_packer.diagnostics.subprocess.run', side_effect=self.run_process).start()

    def make_template(self, payload=b''):
        with zipfile.ZipFile(self.template, 'w') as archive:
            archive.writestr('AndroidManifest.xml', b'manifest')
            archive.writestr('classes.dex', b'nonexecuted-runtime-fixture')
            archive.writestr('assets/script.lc', payload)
            archive.writestr('lib/arm64-v8a/libfixture.so', b'nonexecuted-library-fixture')

    def run_process(self, args, **options):
        self.commands.append((args, options))
        if args[1:4] == ['dump', '--values', 'resources']:
            staged = Path(args[-1])
            self.assertTrue(staged.is_file())
            self.assertTrue(str(staged.resolve()).isascii())
            self.assertNotEqual(staged.resolve(), self.template.resolve())
            self.assertEqual(staged.read_bytes(), self.template.read_bytes())
            self.staged_paths.append(staged)
            if self.dump_error:
                raise self.dump_error
            return subprocess.CompletedProcess(args, 0, self.dump, '')
        command = ' '.join(args)
        if 'apktool.jar' in command:
            output, code = '3.0.3', 0
        elif 'apksigner.jar' in command:
            output, code = '0.9', 0
        else:
            output, code = {
                'java.exe': ('openjdk version "17.0.19"', 0),
                'aapt.exe': ('Android Asset Packaging Tool, v0.2-123', 0),
                'zipalign.exe': ('Zip alignment utility\nUsage: zipalign <align> input output', 2),
                'keytool.exe': ('release, PrivateKeyEntry, fingerprint', 0),
            }[Path(args[0]).name]
        return subprocess.CompletedProcess(args, code, output, '')

    def report(self, **changes):
        return check_environment(replace(self.config, **changes))

    def item(self, report, key):
        matches = [item for item in report.items if item.key == key]
        self.assertEqual(len(matches), 1, f'missing or duplicate diagnostic: {key}')
        return matches[0]

    def test_identified_v46_empty_placeholder_accepts_eflc_without_claiming_authorization_or_execution(self):
        report = self.report()
        item = self.item(report, 'compatibility')
        self.assertEqual(item.status, 'pass')
        self.assertTrue(report.build_ready)
        self.assertIn('4.6', item.detail)
        self.assertIn('EFLC', item.detail.upper())
        self.assertRegex(item.detail, '授权|发布')
        self.assertRegex(item.detail, '设备|运行')
        self.assertRegex(item.detail, '不代表|不能|未验证')

    def test_official_placeholder_publication_blocks_build_separately_from_format(self):
        self.dump = publication_dump('TEMP_ELFIN_APPID', '', 'TEMP_APPVERSION_NAME')
        report = self.report()
        self.assertEqual(self.item(report, 'compatibility').status, 'pass')
        publication = self.item(report, 'publication')
        self.assertEqual(publication.status, 'error')
        self.assertTrue(publication.blocking)
        self.assertIn('待配置发布信息', publication.detail)
        self.assertFalse(report.build_ready)
        self.assertNotIn('已支持运行', json.dumps(report.to_dict(), ensure_ascii=False))

    def test_identified_runtime_overrides_the_template_sample_payload_marker(self):
        self.make_template(b'\x0a\x14sample-placeholder')
        report = self.report()
        self.assertEqual(self.item(report, 'compatibility').status, 'pass')
        self.assertEqual(self.item(report, 'publication').status, 'pass')

    def test_valid_publication_only_passes_resource_completeness(self):
        report = self.report()
        item = self.item(report, 'publication')
        self.assertEqual(item.status, 'pass')
        self.assertTrue(item.blocking)
        self.assertRegex(item.detail, '资源|字段')
        self.assertRegex(item.detail, '授权')
        self.assertRegex(item.detail, '未验证|不能|不代表')
        self.assertNotIn('SYNTHETIC-PUBLICATION-INFO', json.dumps(report.to_dict()))

    def test_chinese_template_path_is_staged_to_an_owned_ascii_directory_then_removed(self):
        directory = self.root / '中文模板目录'
        directory.mkdir()
        original = self.template.read_bytes()
        self.template = directory / '脚本模板.apk'
        self.template.write_bytes(original)
        before = set(self.root.iterdir())
        report = self.report(template=self.template)
        self.assertEqual(self.item(report, 'publication').status, 'pass')
        self.assertEqual(len(self.staged_paths), 1)
        self.assertFalse(self.staged_paths[0].parent.exists())
        self.assertEqual(self.template.read_bytes(), original)
        self.assertEqual(set(self.root.iterdir()), before)

    def test_publication_probe_timeout_blocks_and_removes_staging(self):
        self.dump_error = subprocess.TimeoutExpired(['aapt'], 10, output='timeout')
        report = self.report()
        item = self.item(report, 'publication')
        self.assertEqual(item.status, 'error')
        self.assertTrue(item.blocking)
        self.assertFalse(report.build_ready)
        self.assertEqual(len(self.staged_paths), 1)
        self.assertFalse(self.staged_paths[0].parent.exists())

    def test_missing_aapt_prevents_publication_inspection_with_human_remedy(self):
        report = self.report(aapt=None)
        item = self.item(report, 'publication')
        self.assertEqual(item.status, 'error')
        self.assertIn('aapt', item.detail.lower())
        self.assertRegex(item.remedy, '[\u4e00-\u9fff]')
        self.assertFalse(self.staged_paths)

    def test_identified_v46_rejects_legacy_lc_with_a_known_mismatch(self):
        self.compiled.write_bytes(b'\x0a\x14legacy-compiled')
        item = self.item(self.report(), 'compatibility')
        self.assertEqual(item.status, 'error')
        self.assertTrue(item.blocking)
        self.assertIn('4.6', item.detail)
        self.assertIn('0a14', item.detail)

    def test_unknown_eflc_does_not_gain_support_or_publication_claims_from_its_header(self):
        self.make_template(b'eflc-placeholder')
        with patch('lc_packer.templates.classify_runtime', return_value='unknown'):
            report = self.report()
        item = self.item(report, 'compatibility')
        self.assertEqual(item.status, 'warning')
        self.assertTrue(item.blocking)
        self.assertFalse(report.build_ready)
        self.assertFalse(self.staged_paths)

    def test_old_template_and_eflc_remain_a_blocking_known_mismatch(self):
        self.make_template(b'\x0a\x14template-payload')
        with patch('lc_packer.templates.classify_runtime', return_value='unknown'):
            item = self.item(self.report(), 'compatibility')
        self.assertEqual(item.status, 'error')
        self.assertIn('0a14', item.detail)

    def test_exact_46_version_is_read_without_launching_the_assistant(self):
        item = self.item(self.report(), 'assistant')
        self.assertEqual(item.status, 'pass')
        self.assertEqual(item.version, '4.6.0.403389')
        self.assertRegex(item.detail, '未验证|不能|不代表|仅')
        self.assertFalse(any(Path(args[0]).name == 'assistant.exe' for args, _ in self.commands))

    def test_other_46_version_remains_unverified(self):
        with patch('lc_packer.diagnostics._assistant_version', return_value='4.6.0.999999'):
            item = self.item(self.report(), 'assistant')
        self.assertEqual(item.status, 'warning')
        self.assertFalse(item.blocking)

    def test_publication_subprocess_is_bounded_hidden_and_shell_free(self):
        self.report()
        commands = [(args, options) for args, options in self.commands if '--values' in args]
        self.assertEqual(len(commands), 1)
        _, options = commands[0]
        self.assertGreater(options['timeout'], 0)
        self.assertLessEqual(options['timeout'], 10)
        self.assertFalse(options['shell'])
        self.assertEqual(options['stdin'], subprocess.DEVNULL)
        if os.name == 'nt':
            self.assertTrue(options['creationflags'] & subprocess.CREATE_NO_WINDOW)


if __name__ == '__main__':
    unittest.main()
