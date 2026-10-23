"""Only a pinned 4.6 runtime may keep an empty script placeholder."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from lc_packer.template_bundle import create_clean_template
from lc_packer.templates import TemplateError


class V46TemplateBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source.apk'
        self.output = self.root / 'clean.apk'
        self.entries = {
            'AndroidManifest.xml': b'manifest', 'classes.dex': b'primary-code',
            'classes2.dex': b'secondary-code', 'lib/arm64-v8a/libengine.so': b'native-code',
            'assets/plugin.jar': b'plugin-code', 'assets/script.lc': b'',
            'assets/script.prop': b'', 'assets/script.info': b'{"ScriptVersion":"9"}',
            'assets/script.atc': b'private-sample-attachment', 'assets/script.uip': b'private-ui',
            'assets/script.ui': b'private-ui', 'assets/script.uis': b'private-ui',
            'assets/script.rtd': b'private-runtime-data',
            'assets/config.json': b'{"runScriptUpdate":true,"scriptUpdateUrl":"https://private.example","bootAutoStart":true}',
            'assets/supplierconfig.json': b'{"legitimateLicense":"keep"}',
            'assets/inject/config.txt': b'{"TaskId":99,"TaskScriptUrl":"https://private.example","runtimeMode":"keep"}',
            'META-INF/OLD.SF': b'signature', 'META-INF/services/runtime': b'keep-service',
        }
        self.rewrite()

    def rewrite(self):
        with zipfile.ZipFile(self.source, 'w') as archive:
            for name, data in self.entries.items():
                archive.writestr(name, data)

    def test_trusted_v46_empty_placeholder_cleans_sample_without_fabricated_header(self):
        original = self.source.read_bytes()
        with patch('lc_packer.template_bundle.classify_runtime', return_value='assistant-4.6-eflc', create=True):
            create_clean_template(self.source, self.output)
        self.assertEqual(self.source.read_bytes(), original)
        with zipfile.ZipFile(self.output) as archive:
            self.assertEqual(archive.read('assets/script.lc'), b'')
            self.assertEqual(archive.read('assets/script.prop'), b'{}')
            self.assertEqual(json.loads(archive.read('assets/script.info')), {'ScriptVersion': '0'})
            for suffix in ('atc', 'uip', 'ui', 'uis', 'rtd'):
                self.assertEqual(archive.read('assets/script.' + suffix), b'')
            config = json.loads(archive.read('assets/config.json'))
            self.assertFalse(config['runScriptUpdate'])
            self.assertEqual(config['scriptUpdateUrl'], '')
            self.assertTrue(config['bootAutoStart'])
            inject = json.loads(archive.read('assets/inject/config.txt'))
            self.assertEqual(inject['TaskId'], 0)
            self.assertEqual(inject['TaskScriptUrl'], '')
            self.assertEqual(inject['runtimeMode'], 'keep')
            self.assertFalse(any(b'private' in archive.read(name) for name in archive.namelist()))

    def test_v46_cleanup_preserves_every_code_entry_and_auth_configuration(self):
        with patch('lc_packer.template_bundle.classify_runtime', return_value='assistant-4.6-eflc', create=True):
            create_clean_template(self.source, self.output)
        with zipfile.ZipFile(self.output) as archive:
            for name in ('AndroidManifest.xml', 'classes.dex', 'classes2.dex',
                         'lib/arm64-v8a/libengine.so', 'assets/plugin.jar',
                         'assets/supplierconfig.json', 'META-INF/services/runtime'):
                self.assertEqual(hashlib.sha256(archive.read(name)).hexdigest(),
                                 hashlib.sha256(self.entries[name]).hexdigest())
            self.assertNotIn('META-INF/OLD.SF', archive.namelist())

    def test_untrusted_empty_or_short_payload_still_rejects_without_output(self):
        for payload in (b'', b'e', b'efl'):
            with self.subTest(payload=payload):
                self.entries['assets/script.lc'] = payload
                self.rewrite()
                with patch('lc_packer.template_bundle.classify_runtime', return_value='unknown', create=True):
                    with self.assertRaises(TemplateError):
                        create_clean_template(self.source, self.output)
                self.assertFalse(self.output.exists())

    def test_trusted_profile_does_not_make_a_short_nonempty_header_valid(self):
        self.entries['assets/script.lc'] = b'efl'
        self.rewrite()
        with patch('lc_packer.template_bundle.classify_runtime', return_value='assistant-4.6-eflc', create=True):
            with self.assertRaises(TemplateError):
                create_clean_template(self.source, self.output)
        self.assertFalse(self.output.exists())

    def test_trusted_v46_sample_payload_cleans_to_empty_instead_of_fake_eflc(self):
        self.entries['assets/script.lc'] = b'eflc-private-sample'
        self.rewrite()
        with patch('lc_packer.template_bundle.classify_runtime', return_value='assistant-4.6-eflc', create=True):
            create_clean_template(self.source, self.output)
        with zipfile.ZipFile(self.output) as archive:
            self.assertEqual(archive.read('assets/script.lc'), b'')


if __name__ == '__main__':
    unittest.main()
