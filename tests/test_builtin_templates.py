"""The built-in catalog is data, never a source of arbitrary filesystem paths."""
import hashlib
import importlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from lc_packer.templates import TemplateError


class BuiltinTemplatesTests(unittest.TestCase):
    def setUp(self):
        self.module = importlib.import_module('lc_packer.builtin_templates')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.assets = self.root / 'templates'
        self.assets.mkdir()
        self.catalog = self.root / 'catalog.json'
        self.payload = b'fake-template-resource'
        (self.assets / 'sample.apk').write_bytes(self.payload)
        self.row = {'id': 'sample', 'label': '示例模板', 'file': 'sample.apk',
                    'sha256': hashlib.sha256(self.payload).hexdigest(), 'size': len(self.payload),
                    'description': '未实测', 'verified': False, 'abis': ['x86'], 'format': 'old-0a14'}
        self.write_catalog([self.row])
        self.addCleanup(patch.stopall)
        patch.object(self.module, '_CATALOG_PATH', self.catalog).start()
        patch.object(self.module, '_TEMPLATES_DIR', self.assets).start()

    def write_catalog(self, rows):
        self.catalog.write_text(json.dumps({'templates': rows}), encoding='utf-8')

    def test_loads_metadata_and_resolves_a_real_file(self):
        self.assertEqual(self.module.load_templates(), (self.row,))
        self.assertEqual(self.module.template_path('sample'), self.assets / 'sample.apk')

    def freeze_in(self, folder):
        folder.mkdir()
        patch.object(sys, 'frozen', True, create=True).start()
        patch.object(sys, 'executable', str(folder / 'LC打包.exe')).start()
        return folder / 'lc_packer/assets/templates/sample.apk'

    def test_single_exe_persists_missing_apk_and_reuses_it_after_restart(self):
        expected = self.freeze_in(self.root / '移动目录')
        self.assertEqual(self.module.template_path('sample'), expected)
        self.assertEqual(expected.read_bytes(), self.payload)
        (self.assets / 'sample.apk').unlink()
        self.assertEqual(self.module.template_path('sample'), expected)

    def test_default_uses_the_application_directory_even_with_stale_extraction_path(self):
        from lc_packer.app import default_settings
        self.write_catalog([{**self.row, 'id': 'root-510', 'file': 'root-510.apk'}])
        (self.assets / 'root-510.apk').write_bytes(self.payload)
        expected = self.freeze_in(self.root / 'LC').with_name('root-510.apk')
        with patch('lc_packer.app.__file__', str(self.root / '_MEI123/lc_packer/app.py')):
            self.assertEqual(default_settings()['template'], str(expected))
        self.assertEqual(expected.read_bytes(), self.payload)

    def test_external_choice_still_loads_when_default_has_a_conflict(self):
        from lc_packer.app import load_settings
        self.write_catalog([{**self.row, 'id': 'root-510', 'file': 'root-510.apk'}])
        expected = self.freeze_in(self.root / 'LC').with_name('root-510.apk')
        expected.parent.mkdir(parents=True)
        expected.write_bytes(b'changed')
        config = self.root / 'config.json'
        config.write_text(json.dumps({'template': 'D:/custom/root-510.apk'}), encoding='utf-8')
        self.assertEqual(load_settings(config)['template'], 'D:/custom/root-510.apk')
        self.assertEqual(expected.read_bytes(), b'changed')

    def test_conflicting_local_copy_is_never_replaced_or_used(self):
        from lc_packer.templates import inspect_template
        expected = self.freeze_in(self.root / 'LC')
        expected.parent.mkdir(parents=True)
        bad = b'x' * len(self.payload)
        expected.write_bytes(bad)
        with self.assertRaisesRegex(TemplateError, 'SHA-256'):
            self.module.template_path('sample')
        with self.assertRaisesRegex(TemplateError, 'SHA-256'):
            inspect_template(expected)
        self.assertEqual(expected.read_bytes(), bad)

    def test_corrupt_embedded_template_leaves_no_partial_file(self):
        expected = self.freeze_in(self.root / 'LC')
        (self.assets / 'sample.apk').write_bytes(b'wrong')
        with self.assertRaises(TemplateError):
            self.module.template_path('sample')
        self.assertFalse(expected.exists())
        self.assertEqual(list(expected.parent.glob('*')), [])

    def test_saved_builtin_and_old_mei_reference_follow_exe_but_namesakes_do_not(self):
        from lc_packer.app import load_settings, save_settings
        first = self.freeze_in(self.root / 'old')
        config = self.root / 'local-config.json'
        save_settings(config, {'template': first.as_posix()})
        self.assertEqual(json.loads(config.read_text('utf-8'))['template'],
                         'lc_packer/assets/templates/sample.apk')
        second = self.freeze_in(self.root / '新目录')
        self.assertEqual(load_settings(config)['template'], str(second))
        self.assertEqual(second.read_bytes(), self.payload)
        legacy = r'C:\Temp\_MEI123456\lc_packer\assets\templates\sample.apk'
        config.write_text(json.dumps({'template': legacy}), encoding='utf-8')
        self.assertEqual(load_settings(config)['template'], str(second))
        self.assertEqual(self.module.template_setting(legacy.upper()), str(second))
        for external in ('D:/other/sample.apk', 'D:/other/lc_packer/assets/templates/sample.apk',
                         'D:/_MEIBackup/lc_packer/assets/templates/sample.apk',
                         'D:/_MEI123456/custom/sample.apk', 'D:/_MEI123456/lc_packer/assets/templates/custom.apk'):
            with self.subTest(external=external):
                save_settings(config, {'template': external})
                self.assertEqual(load_settings(config)['template'], external)

    def test_registry_rejects_paths_and_invalid_hashes(self):
        for field, value in (('file', '../outside.apk'), ('file', 'C:\\outside.apk'),
                             ('file', '/outside.apk'), ('file', 'nested/sample.apk'),
                             ('file', '..\\outside.apk'), ('sha256', 'a' * 63),
                             ('sha256', 'g' * 64), ('id', '../sample'),
                             ('size', True), ('verified', 'false'), ('abis', ['../x86'])):
            with self.subTest(field=field, value=value):
                self.write_catalog([{**self.row, field: value}])
                with self.assertRaises(TemplateError):
                    self.module.load_templates()

    def test_registry_rejects_duplicate_ids_and_files(self):
        for second in ({**self.row, 'file': 'other.apk'}, {**self.row, 'id': 'other'}):
            with self.subTest(second=second):
                self.write_catalog([self.row, second])
                with self.assertRaises(TemplateError):
                    self.module.load_templates()

    def test_unknown_missing_and_modified_templates_are_rejected(self):
        with self.assertRaises(TemplateError):
            self.module.template_path('unknown')
        (self.assets / 'sample.apk').unlink()
        with self.assertRaises(TemplateError):
            self.module.template_path('sample')
        (self.assets / 'sample.apk').write_bytes(b'changed-content')
        with self.assertRaises(TemplateError):
            self.module.template_path('sample')
        (self.assets / 'sample.apk').write_bytes(b'x' * len(self.payload))
        with self.assertRaises(TemplateError):
            self.module.template_path('sample')

    def test_symbolic_link_to_an_outside_file_is_rejected(self):
        outside = self.root / 'outside.apk'
        outside.write_bytes(self.payload)
        link = self.assets / 'sample.apk'
        link.unlink()
        try:
            link.symlink_to(outside)
        except OSError:
            self.skipTest('Creating file symlinks requires permission on this Windows installation')
        with self.assertRaises(TemplateError):
            self.module.template_path('sample')

    def test_malformed_catalog_is_reported_as_a_template_error(self):
        for content in ('{', '{"templates": {}}', '{"templates": [null]}', '{"templates": []}'):
            with self.subTest(content=content):
                self.catalog.write_text(content, encoding='utf-8')
                with self.assertRaises(TemplateError):
                    self.module.load_templates()


class PackagedBuiltinTemplatesTests(unittest.TestCase):
    def test_all_packaged_templates_have_matching_hashes_and_unique_names(self):
        module = importlib.import_module('lc_packer.builtin_templates')
        rows = module.load_templates()
        self.assertEqual(len(rows), 17)
        self.assertEqual(rows[0]['id'], 'root-510')
        self.assertEqual([row['id'] for row in rows if row['verified']], ['root-510'])
        for row in rows:
            with self.subTest(template=row['id']):
                path = module.template_path(row['id'])
                self.assertEqual(path.name, row['file'])
                self.assertEqual(path.stat().st_size, row['size'])
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), row['sha256'])
                self.assertEqual(row['format'], 'eflc' if row['id'] == 'assistant-46' else 'old-0a14')

    def test_v46_candidate_is_clean_identified_and_explicitly_unverified(self):
        import zipfile
        from lc_packer.runtime_profiles import V46_PROFILE
        from lc_packer.templates import inspect_template
        module = importlib.import_module('lc_packer.builtin_templates')
        row = next(row for row in module.load_templates() if row['id'] == 'assistant-46')
        self.assertFalse(row['verified'])
        self.assertEqual(row['runtime_profile'], V46_PROFILE)
        self.assertIn('待配置发布信息', row['description'])
        self.assertIn('设备未实测', row['description'])
        path = module.template_path(row['id'])
        info = inspect_template(path)
        self.assertEqual(info.runtime_profile, V46_PROFILE)
        self.assertEqual(info.payload_header, b'')
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(archive.read('assets/script.prop'), b'{}')
            self.assertEqual(json.loads(archive.read('assets/script.info')), {'ScriptVersion': '0'})
            for suffix in ('lc', 'atc', 'uip', 'ui', 'uis', 'rtd'):
                self.assertEqual(archive.read('assets/script.' + suffix), b'')
