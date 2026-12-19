"""Profile-aware builds keep the legacy path and isolate the 4.6 candidate."""
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from lc_packer.build import BuildError, BuildMetadata, BuildService, BuildTools, prepare_decoded
from lc_packer.compiler import CompiledScript
from lc_packer.project import MqbProject, read_project
from lc_packer.templates import TemplateInfo


V46 = 'assistant-4.6-eflc'


class V46BackendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        paths = []
        for name in ('java', 'apktool.jar', 'aapt', 'zipalign', 'apksigner.jar'):
            path = self.root / name
            path.write_bytes(b'tool fixture')
            paths.append(path)
        self.tools = BuildTools(*paths)
        self.metadata = BuildMetadata('com.example.candidate', 'Candidate', 2, '2.0')
        self.project = MqbProject('sample.mq', b'TracePrint "hello"', None, None, None, ())
        self.template_path = self.root / 'template.apk'
        with zipfile.ZipFile(self.template_path, 'w') as archive:
            for name, data in {
                'AndroidManifest.xml': b'manifest', 'classes.dex': b'engine-code',
                'assets/script.lc': b'', 'assets/script.prop': b'',
                'assets/script.info': b'{"ScriptVersion":"0"}',
                'assets/script.uip': b'', 'assets/script.atc': b'', 'assets/script.rtd': b'',
            }.items():
                archive.writestr(name, data)

    def compiled(self, data=b'eflc-payload'):
        path = self.root / 'input.lc'
        path.write_bytes(data)
        return CompiledScript(path, hashlib.sha256(data).hexdigest(), 'precompiled')

    def template(self, *, profile=V46, header=b'', digest=None, path=None):
        path = path or self.template_path
        return TemplateInfo(path=path, abis=('x86',), script_assets=(
            'assets/script.lc', 'assets/script.prop', 'assets/script.info',
            'assets/script.uip', 'assets/script.atc', 'assets/script.rtd'),
            payload_header=header, runtime_profile=profile,
            template_sha256=digest if digest is not None else hashlib.sha256(path.read_bytes()).hexdigest())

    def decoded(self, destination):
        destination.mkdir()
        (destination / 'assets').mkdir()
        for suffix in ('lc', 'prop', 'uip', 'atc', 'rtd', 'info', 'ui', 'uis'):
            (destination / 'assets' / ('script.' + suffix)).write_bytes(
                b'{"ScriptVersion":"0"}' if suffix == 'info' else b'old sample')
        (destination / 'assets' / 'out_script.lc').write_bytes(b'old sample')
        (destination / 'classes.dex').write_bytes(b'unchanged-runtime')
        (destination / 'classes2.dex').write_bytes(b'unchanged-second-runtime')
        (destination / 'lib' / 'x86').mkdir(parents=True)
        (destination / 'lib' / 'x86' / 'runtime.so').write_bytes(b'unchanged-native')
        (destination / 'assets' / 'supplierconfig.json').write_bytes(b'{"license":"legitimate"}')
        (destination / 'AndroidManifest.xml').write_text(
            '<manifest xmlns:android="http://schemas.android.com/apk/res/android" '
            'package="com.original.app"><application android:name=".App">'
            '<activity android:name=".Main"><intent-filter><category '
            'android:name="android.intent.category.LAUNCHER"/></intent-filter></activity>'
            '</application></manifest>', encoding='utf-8')
        (destination / 'apktool.yml').write_text(
            'versionInfo:\n  versionCode: 1\n  versionName: 1.0\n', encoding='utf-8')
        (destination / 'res' / 'values').mkdir(parents=True)
        # Synthetic format fixtures only; these do not identify a publisher.
        (destination / 'res' / 'values' / 'publication.xml').write_text(
            '<resources><string name="elfin_appid">123456789</string>'
            '<string name="elfin_appinfo">SYNTHETIC-PUBLICATION-INFO</string>'
            '<string name="pay_vsersion">SYNTHETIC-4.6</string></resources>', encoding='utf-8')

    def test_v46_rejects_legacy_payload_even_with_unknown_format_acknowledged(self):
        service = BuildService(self.tools, workspace=self.workspace,
                               runner=lambda *args, **kwargs: self.fail('tools must not run'))
        with self.assertRaisesRegex(BuildError, '4.6.*0a14|4.6.*3.7.2|4.6.*旧'):
            service.build(self.project, self.template(), self.compiled(b'\x0a\x14legacy'),
                          self.root / 'output.apk', self.metadata, None,
                          acknowledge_unknown_format=True)

    def test_unknown_eflc_or_unknown_v46_payload_cannot_bypass_runtime_checks(self):
        service = BuildService(self.tools, workspace=self.workspace,
                               runner=lambda *args, **kwargs: self.fail('tools must not run'))
        for profile, header, payload in (('unknown', b'eflc', b'eflc-payload'),
                                          (V46, b'', b'unknown-payload')):
            with self.subTest(profile=profile, payload=payload):
                with patch('lc_packer.build.inspect_template', side_effect=lambda path:
                           self.template(path=path, profile=profile, header=header)), \
                     self.assertRaisesRegex(BuildError, '4.6.*(?:识别|EFLC)'):
                    service.build(self.project, self.template(profile=profile, header=header),
                                  self.compiled(payload), self.root / 'output.apk', self.metadata,
                                  None, acknowledge_unknown_format=True)

    def test_v46_imports_are_blocked_even_when_dependency_file_is_supplied(self):
        plugin = self.root / 'plugin.dll'
        plugin.write_bytes(b'not validated for embedding')
        project = MqbProject('sample.mq', b'Import "plugin.dll"', None, None, None, ('plugin.dll',))
        service = BuildService(self.tools, workspace=self.workspace,
                               runner=lambda *args, **kwargs: self.fail('tools must not run'))
        with self.assertRaisesRegex(BuildError, '4.6.*(?:Import|插件|命令库)'):
            service.build(project, self.template(), self.compiled(), self.root / 'output.apk',
                          self.metadata, None, dependency_files=(plugin,),
                          acknowledge_unknown_format=True)

    def test_v46_empty_properties_become_valid_object_and_code_is_unchanged(self):
        decoded = self.root / 'decoded'
        self.decoded(decoded)
        compiled = self.compiled()
        prepare_decoded(decoded, self.project, compiled, self.metadata, runtime_profile=V46)
        self.assertEqual((decoded / 'assets' / 'script.lc').read_bytes(), b'eflc-payload')
        self.assertEqual((decoded / 'assets' / 'script.prop').read_bytes(), b'{}')
        self.assertEqual((decoded / 'assets' / 'script.info').read_bytes(), b'{"ScriptVersion":"0"}')
        for name in ('script.uip', 'script.atc', 'script.rtd', 'script.ui', 'script.uis', 'out_script.lc'):
            self.assertEqual((decoded / 'assets' / name).read_bytes(), b'')
        for name, data in {'classes.dex': b'unchanged-runtime',
                           'classes2.dex': b'unchanged-second-runtime',
                           'lib/x86/runtime.so': b'unchanged-native',
                           'assets/supplierconfig.json': b'{"license":"legitimate"}'}.items():
            self.assertEqual((decoded / name).read_bytes(), data)
        self.assertEqual(compiled.path.read_bytes(), b'eflc-payload')
        self.assertIsNone(self.project.properties)

    def test_v46_preserves_property_semantics_for_the_gbk_runtime_reader(self):
        for encoding in ('utf-8', 'gb18030'):
            with self.subTest(encoding=encoding):
                decoded = self.root / encoding
                self.decoded(decoded)
                values = {'Name': '示例😀', 'Version': '1.0', 'BestResolution': {'X': 1080, 'Y': 1920}}
                properties = json.dumps(values, ensure_ascii=False).encode(encoding)
                project = MqbProject('sample.mq', b'source', properties, b'uip bytes', b'atc bytes', ())
                prepare_decoded(decoded, project, self.compiled(), self.metadata, runtime_profile=V46)
                output = (decoded / 'assets' / 'script.prop').read_bytes()
                self.assertTrue(output.isascii())
                self.assertEqual(json.loads(output.decode('gbk')), values)
                self.assertEqual(project.properties, properties)
                self.assertEqual((decoded / 'assets' / 'script.uip').read_bytes(), b'uip bytes')
                self.assertEqual((decoded / 'assets' / 'script.atc').read_bytes(), b'atc bytes')

    def test_v46_invalid_properties_are_rejected_before_assets_are_changed(self):
        for index, properties in enumerate((b'   ', b'not json', b'[]', b'null', b'"text"', b'{"x":NaN}')):
            with self.subTest(properties=properties):
                decoded = self.root / ('invalid-' + str(index))
                self.decoded(decoded)
                project = MqbProject('sample.mq', b'source', properties, None, None, ())
                with self.assertRaisesRegex(BuildError, '4.6.*prop.*JSON'):
                    prepare_decoded(decoded, project, self.compiled(), self.metadata, runtime_profile=V46)
                self.assertEqual((decoded / 'assets' / 'script.lc').read_bytes(), b'old sample')

    def fake_runner(self, args, *, stage, **kwargs):
        if stage == 'decode-template':
            self.decoded(Path(args[args.index('-o') + 1]))
        elif stage == 'build-apk':
            destination = Path(args[args.index('-o') + 1])
            decoded = Path(args[-1])
            with zipfile.ZipFile(destination, 'w') as archive:
                for path in decoded.rglob('*'):
                    if path.is_file():
                        archive.write(path, path.relative_to(decoded).as_posix())
        elif stage == 'verify-metadata':
            return ("package: name='com.example.candidate' versionCode='2' versionName='2.0'\n"
                    "launchable-activity: name='com.original.app.Main'\n")
        else:
            self.fail('unexpected external stage: ' + stage)
        return ''

    def build_candidate(self, *, changed=None, signed_payload=None):
        template = self.template()
        def inspect(path):
            return changed or self.template(path=path)
        def sign(unsigned, signed, *args, **kwargs):
            if signed_payload is None:
                shutil.copyfile(unsigned, signed)
            else:
                with zipfile.ZipFile(signed, 'w') as archive:
                    if signed_payload is not False:
                        archive.writestr('assets/script.lc', signed_payload)
        with patch('lc_packer.build.inspect_template', side_effect=inspect), \
             patch('lc_packer.build.sign_apk', side_effect=sign):
            return BuildService(self.tools, workspace=self.workspace, runner=self.fake_runner).build(
                self.project, template, self.compiled(), self.root / 'output.apk', self.metadata, None)

    def test_mqb_resources_are_embedded_without_opt_in_or_warnings(self):
        project = self.root / 'sample.mqb'
        with zipfile.ZipFile(project, 'w') as archive:
            archive.writestr('sample.mq', b'TracePrint "hello"')
            archive.writestr('sample.uip', b'ui\x00\xff')
            archive.writestr('sample.atc', b'\x00attachment\x80')
        self.project = read_project(project)
        result = self.build_candidate()
        self.assertEqual(result.warnings, ())
        with zipfile.ZipFile(result.path) as archive:
            self.assertEqual(archive.read('assets/script.uip'), b'ui\x00\xff')
            self.assertEqual(archive.read('assets/script.atc'), b'\x00attachment\x80')

    def test_legacy_native_resources_are_embedded_silently_by_default(self):
        header = b'\x0a\x14legacy'
        def inspect(path):
            return self.template(path=path, profile='old-0a14', header=header)
        source = self.root / 'native.mq'
        source.write_bytes(b'TracePrint "hello"')
        service = BuildService(self.tools, workspace=self.workspace, runner=self.fake_runner)
        for index, (uip, atc) in enumerate(((b'\x00UI', None), (None, b'ATC\xff'), (b'UI', b'ATC'))):
            with self.subTest(uip=uip, atc=atc):
                for suffix, data in (('.uip', uip), ('.atc', atc)):
                    path = source.with_suffix(suffix)
                    if data is None:
                        path.unlink(missing_ok=True)
                    else:
                        path.write_bytes(data)
                with patch('lc_packer.build.inspect_template', side_effect=inspect), \
                     patch('lc_packer.build.sign_apk', side_effect=lambda unsigned, signed, *a, **k:
                           shutil.copyfile(unsigned, signed)):
                    result = service.build(read_project(source), inspect(self.template_path),
                                           self.compiled(header), self.root / f'{index}.apk',
                                           self.metadata, None)
                self.assertEqual(result.warnings, ())
                with zipfile.ZipFile(result.path) as archive:
                    self.assertEqual(archive.read('assets/script.uip'), uip or b'')
                    self.assertEqual(archive.read('assets/script.atc'), atc or b'')

    def test_profile_acceptance_builds_eflc_without_unknown_acknowledgement(self):
        original = self.template_path.read_bytes()
        result = self.build_candidate()
        with zipfile.ZipFile(result.path) as archive:
            self.assertEqual(archive.read('assets/script.lc'), b'eflc-payload')
            self.assertEqual(archive.read('assets/script.prop'), b'{}')
            self.assertEqual(archive.read('res/values/publication.xml'),
                             b'<resources><string name="elfin_appid">123456789</string>'
                             b'<string name="elfin_appinfo">SYNTHETIC-PUBLICATION-INFO</string>'
                             b'<string name="pay_vsersion">SYNTHETIC-4.6</string></resources>')
        self.assertEqual(self.template_path.read_bytes(), original)
        self.assertFalse(result.device_execution)
        self.assertFalse(result.warnings)

    def test_raw_publication_placeholders_stop_before_preparation_build_or_sign(self):
        stages = []
        def runner(args, *, stage, **kwargs):
            stages.append(stage)
            result = self.fake_runner(args, stage=stage, **kwargs)
            if stage == 'decode-template':
                decoded = Path(args[args.index('-o') + 1])
                (decoded / 'res' / 'values' / 'publication.xml').write_text(
                    '<resources><string name="elfin_appid">TEMP_ELFIN_APPID</string>'
                    '<string name="elfin_appinfo"></string>'
                    '<string name="pay_vsersion">TEMP_APPVERSION_NAME</string></resources>',
                    encoding='utf-8')
            return result
        def sign(unsigned, signed, *args, **kwargs):
            shutil.copyfile(unsigned, signed)
        with patch('lc_packer.build.inspect_template', side_effect=lambda path: self.template(path=path)), \
             patch('lc_packer.build.sign_apk', side_effect=sign), \
             patch('lc_packer.build.prepare_decoded', wraps=prepare_decoded) as prepare:
            with self.assertRaisesRegex(BuildError, '发布.*应用编号') as caught:
                BuildService(self.tools, workspace=self.workspace, runner=runner).build(
                    self.project, self.template(), self.compiled(), self.root / 'output.apk',
                    self.metadata, None, acknowledge_unknown_format=True)
            self.assertNotIn('TEMP_ELFIN_APPID', str(caught.exception))
            prepare.assert_not_called()
        self.assertEqual(stages, ['decode-template'])
        self.assertFalse((self.root / 'output.apk').exists())

    def test_legacy_build_does_not_require_new_publication_fields(self):
        header = b'\x0a\x14legacy'
        def runner(args, *, stage, **kwargs):
            result = self.fake_runner(args, stage=stage, **kwargs)
            if stage == 'decode-template':
                decoded = Path(args[args.index('-o') + 1])
                (decoded / 'res' / 'values' / 'publication.xml').unlink()
            return result
        def inspect(path):
            return self.template(path=path, profile='old-0a14', header=header)
        with patch('lc_packer.build.inspect_template', side_effect=inspect), \
             patch('lc_packer.build.sign_apk', side_effect=lambda unsigned, signed, *a, **k:
                   shutil.copyfile(unsigned, signed)):
            result = BuildService(self.tools, workspace=self.workspace, runner=runner).build(
                self.project, inspect(self.template_path), self.compiled(header),
                self.root / 'output.apk', self.metadata, None)
        with zipfile.ZipFile(result.path) as archive:
            self.assertEqual(archive.read('assets/script.lc'), header)

    def test_reinspection_rejects_sha_or_profile_change_before_decode(self):
        for change in ({'digest': '0' * 64}, {'profile': 'unknown'}):
            with self.subTest(change=change):
                with self.assertRaisesRegex(BuildError, '模板.*变化'):
                    self.build_candidate(changed=self.template(**change))
                self.assertFalse((self.root / 'output.apk').exists())

    def test_final_profile_payload_must_exist_and_match_captured_sha(self):
        for value in (False, b'eflc-tampered'):
            with self.subTest(payload=value):
                with self.assertRaisesRegex(BuildError, '最终 APK.*脚本'):
                    self.build_candidate(signed_payload=value)
                self.assertFalse((self.root / 'output.apk').exists())


if __name__ == '__main__':
    unittest.main()
