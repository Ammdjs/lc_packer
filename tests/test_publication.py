"""Publication-format checks reject unusable templates without exposing values."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from lc_packer.publication import (
    PublicationError, validate_aapt_publication, validate_decoded_publication,
)


# Synthetic format fixtures only; these do not identify or authorize a publisher.
VALID = {'elfin_appid': '123456789', 'elfin_appinfo': 'SYNTHETIC-PUBLICATION-INFO',
         'pay_vsersion': 'SYNTHETIC-4.6'}
LABELS = {'elfin_appid': '应用编号', 'elfin_appinfo': '应用信息', 'pay_vsersion': '发布版本'}


def resources(values):
    return '<resources>' + ''.join(
        f'<string name="{name}">{value}</string>' for name, value in values.items()) + '</resources>'


def dump(values, *, kind='string8', prefix='resource'):
    return '\n'.join(
        f'        {prefix} 0x7f100{index:03x} com.synthetic:string/{name}: '
        f't=0x03 d=0x000000dc (s=0x0008 r=0x00)\n          ({kind}) "{value}"'
        for index, (name, value) in enumerate(values.items()))


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def write_resources(self, values, *, directory='values', filename='publication.xml'):
        path = self.root / 'res' / directory / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(resources(values), encoding='utf-8')
        return path

    def test_literal_publication_fields_are_checked_without_modifying_resources(self):
        path = self.write_resources(VALID)
        original = path.read_bytes()
        self.assertIsNone(validate_decoded_publication(self.root))
        self.assertEqual(path.read_bytes(), original)
        self.assertIsNone(validate_aapt_publication(dump(VALID)))

    def test_positive_app_id_uses_ascii_decimal_and_java_signed_long_range(self):
        for value in ('1', '000123', '9223372036854775807'):
            with self.subTest(accepted=value):
                values = dict(VALID, elfin_appid=value)
                self.write_resources(values)
                validate_decoded_publication(self.root)
                validate_aapt_publication(dump(values))
        for value in ('', '0', '-1', '+1', '1.0', ' 123 ', '１２３',
                      '9223372036854775808', 'TEMP_ELFIN_APPID'):
            with self.subTest(rejected=value):
                values = dict(VALID, elfin_appid=value)
                self.write_resources(values)
                with self.assertRaisesRegex(PublicationError, '应用编号'):
                    validate_decoded_publication(self.root)
                with self.assertRaisesRegex(PublicationError, '应用编号'):
                    validate_aapt_publication(dump(values))

    def test_missing_and_placeholder_metadata_errors_name_fields_without_values(self):
        for name, label in LABELS.items():
            with self.subTest(missing=name):
                values = {key: value for key, value in VALID.items() if key != name}
                self.write_resources(values)
                with self.assertRaisesRegex(PublicationError, label):
                    validate_decoded_publication(self.root)
                with self.assertRaisesRegex(PublicationError, label):
                    validate_aapt_publication(dump(values))
        for name in ('elfin_appinfo', 'pay_vsersion'):
            for value in ('', '   ', 'TEMP_PRIVATE_PUBLICATION_VALUE'):
                with self.subTest(field=name, rejected=value):
                    values = dict(VALID, **{name: value})
                    self.write_resources(values)
                    with self.assertRaisesRegex(PublicationError, LABELS[name]) as decoded:
                        validate_decoded_publication(self.root)
                    with self.assertRaisesRegex(PublicationError, LABELS[name]) as aapt:
                        validate_aapt_publication(dump(values))
                    if value.strip():
                        self.assertNotIn(value, str(decoded.exception))
                        self.assertNotIn(value, str(aapt.exception))
                    self.assertNotIn(name, str(decoded.exception))
                    self.assertNotIn(name, str(aapt.exception))

    def test_localized_overrides_are_validated_even_when_default_is_configured(self):
        self.write_resources(VALID)
        self.write_resources({'elfin_appinfo': 'TEMP_LOCALIZED_PRIVATE'}, directory='values-zh')
        with self.assertRaisesRegex(PublicationError, '应用信息'):
            validate_decoded_publication(self.root)
        with self.assertRaisesRegex(PublicationError, '应用信息'):
            validate_aapt_publication(dump(VALID) + '\n' + dump({'elfin_appinfo': ''}))

    def test_missing_default_configuration_cannot_pass_from_localized_values_alone(self):
        self.write_resources(VALID, directory='values-zh')
        with self.assertRaisesRegex(PublicationError, '应用编号'):
            validate_decoded_publication(self.root)

    def test_xml_string_aliases_resolve_and_their_overrides_are_checked(self):
        values = dict(VALID, elfin_appid='@string/publisher_id', publisher_id='123456789')
        self.write_resources(values)
        validate_decoded_publication(self.root)
        self.write_resources({'publisher_id': 'TEMP_PRIVATE_ALIAS'}, directory='values-zh')
        with self.assertRaisesRegex(PublicationError, '应用编号'):
            validate_decoded_publication(self.root)

    def test_unresolved_ambiguous_and_cyclic_xml_aliases_fail_clearly(self):
        for extra in ('', '<string name="publisher_id">@string/elfin_appid</string>',
                      '<string name="publisher_id">123</string><string name="publisher_id">456</string>'):
            with self.subTest(extra=extra):
                path = self.write_resources(dict(VALID, elfin_appid='@string/publisher_id'))
                path.write_text(path.read_text(encoding='utf-8').replace('</resources>', extra + '</resources>'),
                                encoding='utf-8')
                with self.assertRaisesRegex(PublicationError, '应用编号.*引用'):
                    validate_decoded_publication(self.root)

    def test_repeated_aliases_are_bounded_for_a_small_resource_graph(self):
        aliases = {f'alias_{index}': f'@string/alias_{index + 1}' for index in range(40)}
        aliases['alias_40'] = '123456789'
        self.write_resources(dict(VALID, elfin_appid='@string/alias_0', **aliases))
        self.write_resources(aliases, directory='values-zh')
        try:
            subprocess.run([
                sys.executable, '-c',
                'import sys; from pathlib import Path; '
                'from lc_packer.publication import validate_decoded_publication; '
                'validate_decoded_publication(Path(sys.argv[1]))', str(self.root)],
                cwd=Path(__file__).resolve().parents[1], check=True, capture_output=True, timeout=5)
        except subprocess.TimeoutExpired:
            self.fail('small repeated alias graph must not expand exponentially')

    def test_xml_item_strings_and_android_quoted_literals_are_supported(self):
        path = self.write_resources(VALID)
        path.write_text('<resources><item type="string" name="elfin_appid">"123456789"</item>'
                        '<string name="elfin_appinfo">SYNTHETIC-PUBLICATION-INFO</string>'
                        '<string name="pay_vsersion">SYNTHETIC-4.6</string></resources>', encoding='utf-8')
        validate_decoded_publication(self.root)

    def test_unreadable_malformed_entity_or_oversized_xml_fails_without_source_details(self):
        path = self.write_resources(VALID)
        for content in ('<resources><string name="elfin_appid">PRIVATE_SECRET',
                        '<!DOCTYPE resources [<!ENTITY secret "PRIVATE_SECRET">]>' + resources(VALID),
                        '<resources>' + ' ' * (2 * 1024 * 1024) + '</resources>'):
            with self.subTest(length=len(content)):
                path.write_text(content, encoding='utf-8')
                with self.assertRaises(PublicationError) as caught:
                    validate_decoded_publication(self.root)
                self.assertNotIn('PRIVATE_SECRET', str(caught.exception))

    def test_entity_declarations_cannot_bypass_limits_with_a_different_xml_encoding(self):
        path = self.write_resources(VALID)
        path.write_bytes(('<!DOCTYPE resources [<!ENTITY secret "PRIVATE_SECRET">]>'
                          + resources(VALID)).encode('utf-16'))
        with self.assertRaises(PublicationError) as caught:
            validate_decoded_publication(self.root)
        self.assertNotIn('PRIVATE_SECRET', str(caught.exception))

    def test_aapt_reads_real_exact_resource_entries_and_both_string_encodings(self):
        validate_aapt_publication(dump(VALID, kind='string16'))
        text = dump(VALID, prefix='spec resource') + '\n' + dump(
            {name + '_1': value for name, value in VALID.items()})
        with self.assertRaisesRegex(PublicationError, '应用编号'):
            validate_aapt_publication(text)
        text = dump(dict(VALID, elfin_appid='TEMP_ELFIN_APPID'), prefix='spec resource') + '\n' + dump(VALID)
        validate_aapt_publication(text)

    def test_aapt_does_not_take_a_later_resources_string_for_an_unresolved_entry(self):
        for broken in ('t=0x01 d=0x7f100100', 't=0x03 d=0x000000dc'):
            with self.subTest(broken=broken):
                text = ('resource 0x7f100132 com.synthetic:string/elfin_appid: ' + broken + '\n'
                        'resource 0x7f100134 com.synthetic:string/unrelated: t=0x03 d=0x000000dc\n'
                        '  (string8) "123456789"\n' + dump({
                            'elfin_appinfo': VALID['elfin_appinfo'], 'pay_vsersion': VALID['pay_vsersion']}))
                with self.assertRaisesRegex(PublicationError, '应用编号'):
                    validate_aapt_publication(text)

    def test_aapt_unresolved_references_malformed_quotes_and_large_dump_fail_closed(self):
        for value in ('@string/private_alias', 'TEMP_PRIVATE_METADATA', '"malformed'):
            with self.subTest(value=value):
                with self.assertRaisesRegex(PublicationError, '应用信息') as caught:
                    validate_aapt_publication(dump(dict(VALID, elfin_appinfo=value)))
                self.assertNotIn(value, str(caught.exception))
        with self.assertRaises(PublicationError):
            validate_aapt_publication(' ' * (17 * 1024 * 1024))


if __name__ == '__main__':
    unittest.main()
