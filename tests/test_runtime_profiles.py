"""A runtime profile requires pinned code identity, independently of LC headers."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from lc_packer import runtime_profiles
from lc_packer.templates import TemplateError, TemplateInfo, inspect_template, supported_format_pair


V46 = 'assistant-4.6-eflc'
REQUIRED_ASSETS = ('assets/script.lc', 'assets/script.prop', 'assets/script.uip',
                   'assets/script.atc', 'assets/script.rtd', 'assets/script.info')


class RuntimeProfileTests(unittest.TestCase):
    def setUp(self):
        self.module = runtime_profiles
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.path = self.root / 'renamed.apk'
        self.registry = self.root / 'profiles.json'
        self.code = {'classes.dex': b'runtime-dex', 'lib/x86/libmqm.so': b'native-code',
                     'assets/other.dex': b'second-dex', 'assets/engine.jar': b'jar-code',
                     'assets/helper.apk': b'nested-apk', 'assets/lib/helper.so': b'nested-native'}
        self.entries = {'AndroidManifest.xml': b'manifest', **self.code,
                        **{name: b'' for name in REQUIRED_ASSETS}}
        self.profile = {'id': V46, 'required_assets': list(REQUIRED_ASSETS),
                        'code': [{'path': name, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
                                 for name, data in self.code.items()]}
        self.write_registry({'schema_version': 1, 'profiles': [self.profile]})
        self.write_archive()
        self.addCleanup(patch.stopall)
        patch.object(self.module, '_PROFILES_PATH', self.registry).start()

    def write_registry(self, content):
        self.registry.write_text(json.dumps(content), encoding='utf-8')

    def write_archive(self):
        with zipfile.ZipFile(self.path, 'w') as archive:
            for name, data in self.entries.items():
                archive.writestr(name, data)

    def test_pinned_runtime_with_empty_payload_is_identified_after_rename(self):
        info = inspect_template(self.path)
        self.assertEqual(info.runtime_profile, V46)
        self.assertEqual(info.payload_header, b'')
        self.assertTrue(supported_format_pair(info, b'eflc-compiled'))
        self.assertFalse(supported_format_pair(info, b'\x0a\x14old-compiled'))

    def test_real_profile_identity_takes_precedence_over_a_payload_marker(self):
        self.entries['assets/script.lc'] = b'\x0a\x14sample'
        self.write_archive()
        info = inspect_template(self.path)
        self.assertEqual(info.runtime_profile, V46)
        self.assertFalse(supported_format_pair(info, b'\x0a\x14old-compiled'))
        self.assertTrue(supported_format_pair(info, b'eflc-compiled'))

    def test_payload_changes_do_not_change_the_runtime_fingerprint(self):
        self.entries['assets/script.lc'] = b'eflc-user-script'
        self.entries['assets/script.prop'] = b'user-properties'
        self.write_archive()
        self.assertEqual(inspect_template(self.path).runtime_profile, V46)

    def test_renamed_matching_marker_does_not_trust_modified_runtime_code(self):
        for name, original in self.code.items():
            with self.subTest(member=name):
                self.entries[name] = bytes([original[0] ^ 1]) + original[1:]
                self.entries['assets/script.lc'] = b'eflc-sample'
                self.write_archive()
                info = inspect_template(self.path)
                self.assertEqual(info.runtime_profile, 'unknown')
                self.assertFalse(supported_format_pair(info, b'eflc-compiled'))
                self.entries[name] = original

    def test_extra_missing_and_case_changed_code_are_not_the_pinned_runtime(self):
        for variant in ('extra', 'missing', 'case'):
            with self.subTest(variant=variant):
                entries = self.entries.copy()
                if variant == 'extra':
                    self.entries['assets/extra.jar'] = b'extra-code'
                elif variant == 'missing':
                    del self.entries['assets/helper.apk']
                else:
                    self.entries['assets/Other.dex'] = self.entries.pop('assets/other.dex')
                self.write_archive()
                self.assertEqual(inspect_template(self.path).runtime_profile, 'unknown')
                self.entries = entries

    def test_added_daemon_or_jarx_code_container_is_not_the_trusted_runtime(self):
        for name in ('assets/DaemonClient.zip', 'res/raw/eventservice.jarx',
                     'assets/inject/x86/Inject', 'res/raw/elfinject_x86'):
            with self.subTest(container=name):
                self.entries[name] = b'additional executable container'
                self.write_archive()
                self.assertEqual(inspect_template(self.path).runtime_profile, 'unknown')
                del self.entries[name]

    def test_pinned_daemon_and_jarx_containers_are_hashed_and_mutations_rejected(self):
        for name in ('assets/DaemonClient.zip', 'res/raw/eventservice.jarx',
                     'assets/inject/x86/Inject', 'res/raw/elfinject_x86'):
            data = b'pinned-executable-container'
            self.entries[name] = data
            self.profile['code'].append({'path': name, 'size': len(data),
                                         'sha256': hashlib.sha256(data).hexdigest()})
        self.write_registry({'schema_version': 1, 'profiles': [self.profile]})
        self.write_archive()
        self.assertEqual(inspect_template(self.path).runtime_profile, V46)
        for name in ('assets/DaemonClient.zip', 'res/raw/eventservice.jarx',
                     'assets/inject/x86/Inject', 'res/raw/elfinject_x86'):
            original = self.entries[name]
            self.entries[name] = b'X' + original[1:]
            self.write_archive()
            with self.subTest(container=name):
                self.assertEqual(inspect_template(self.path).runtime_profile, 'unknown')
            self.entries[name] = original

    def test_each_required_asset_must_exist_as_a_file_at_its_actual_path(self):
        for name in REQUIRED_ASSETS:
            with self.subTest(asset=name):
                del self.entries[name]
                self.entries[name + '/'] = b''
                self.write_archive()
                self.assertEqual(inspect_template(self.path).runtime_profile, 'unknown')
                del self.entries[name + '/']
                self.entries[name] = b''

    def test_case_changed_required_asset_is_not_the_runtime_layout(self):
        self.entries['assets/SCRIPT.PROP'] = self.entries.pop('assets/script.prop')
        self.write_archive()
        self.assertEqual(inspect_template(self.path).runtime_profile, 'unknown')

    def test_added_executable_with_an_opaque_extension_is_not_the_pinned_runtime(self):
        for magic in (b'\x7fELF', b'dex\n', b'PK\x03\x04', b'MZ\x90\x00', b'#!/s', b'\xca\xfe\xba\xbe'):
            with self.subTest(magic=magic):
                self.entries['assets/opaque.bin'] = magic + b'additional-code'
                self.write_archive()
                self.assertEqual(inspect_template(self.path).runtime_profile, 'unknown')

    def test_project_attachments_do_not_change_code_identity(self):
        self.entries['assets/script.atc'] = b'PK\x03\x04project-attachment'
        self.write_archive()
        self.assertEqual(inspect_template(self.path).runtime_profile, V46)

    def test_invalid_profile_metadata_fails_closed(self):
        variants = (
            {'schema_version': True, 'profiles': [self.profile]},
            {'schema_version': 2, 'profiles': [self.profile]},
            {'schema_version': 1, 'profiles': []},
            {'schema_version': 1, 'profiles': [self.profile, self.profile]},
            {'schema_version': 1, 'profiles': [{**self.profile, 'required_assets': ['../script.lc']}]},
            {'schema_version': 1, 'profiles': [{**self.profile, 'code': []}]},
        )
        for content in variants:
            with self.subTest(content=content):
                self.write_registry(content)
                with self.assertRaises(TemplateError):
                    inspect_template(self.path)

    def test_invalid_code_metadata_cannot_define_a_trusted_runtime(self):
        for field, value in (('path', '../classes.dex'), ('path', 'assets/file.txt'),
                             ('size', True), ('size', 0), ('size', 128 * 1024**2 + 1),
                             ('sha256', 'g' * 64)):
            with self.subTest(field=field, value=value):
                code = [{**self.profile['code'][0], field: value}, *self.profile['code'][1:]]
                self.write_registry({'schema_version': 1, 'profiles': [{**self.profile, 'code': code}]})
                with self.assertRaises(TemplateError):
                    inspect_template(self.path)

    def test_metadata_reads_are_bounded_before_json_parsing(self):
        self.registry.write_bytes(b' ' * (256 * 1024 + 1))
        with self.assertRaises(TemplateError):
            inspect_template(self.path)

    def test_declared_code_size_mismatch_is_rejected_before_decompression(self):
        self.entries['assets/helper.apk'] += b'changed-size'
        self.write_archive()
        with zipfile.ZipFile(self.path) as archive:
            members = {entry.filename.casefold(): entry for entry in archive.infolist()}
            with patch.object(archive, 'open', side_effect=AssertionError('must not decompress code')):
                self.assertEqual(self.module.classify_runtime(archive, members), 'unknown')


class TemplateIdentityTests(unittest.TestCase):
    def test_inventory_records_the_archive_identity_without_inventing_a_profile(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'external.apk'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('AndroidManifest.xml', b'manifest')
                archive.writestr('classes.dex', b'untrusted-runtime')
                archive.writestr('assets/script.lc', b'eflc-payload')
            info = inspect_template(path)
            self.assertEqual(getattr(info, 'template_sha256', ''), hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(getattr(info, 'runtime_profile', ''), 'unknown')

    def test_legacy_byte_pairs_keep_their_original_acceptance_policy(self):
        for template, compiled, expected in (
            (b'\x0a\x14\0\0', b'\x0a\x14payload', True),
            (b'\x0a\x14\0\0', b'eflcpayload', False),
            (b'eflc', b'eflcpayload', False),
            (b'', b'eflcpayload', False),
        ):
            with self.subTest(template=template, compiled=compiled):
                self.assertEqual(supported_format_pair(template, compiled), expected)

    def test_four_argument_template_info_still_uses_the_legacy_policy(self):
        info = TemplateInfo(Path('external.apk'), (), (), b'\x0a\x14\0\0')
        self.assertTrue(supported_format_pair(info, b'\x0a\x14compiled'))
        self.assertFalse(supported_format_pair(info, b'eflccompiled'))


if __name__ == '__main__':
    unittest.main()
