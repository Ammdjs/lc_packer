"""Check required 4.6 publication resource formats without changing vendor data.

These local checks cannot establish server authorization or runtime success.
"""
from pathlib import Path
import json
import re
import xml.etree.ElementTree as ET


_FIELDS = {'elfin_appid': '应用编号', 'elfin_appinfo': '应用信息', 'pay_vsersion': '发布版本'}
_MAX_XML_BYTES = 2 * 1024 * 1024
_MAX_XML_TOTAL_BYTES = 32 * 1024 * 1024
_MAX_XML_FILES = 4096
_MAX_DUMP_CHARACTERS = 16 * 1024 * 1024
_MAX_APP_ID = 9223372036854775807
_ALIAS = re.compile(r'@string/([A-Za-z_][A-Za-z0-9_]*)')
_PLACEHOLDER = re.compile(r'(?:^|[^A-Za-z0-9])TEMP(?:_|$)', re.I)
_RESOURCE = re.compile(r'^\s*resource\s+0x[0-9a-fA-F]+\s+[^\s:]+:([^/\s]+)/([^:\s]+):\s*(.*)$')
_STRING = re.compile(r'^\s*\(string(?:8|16)\)\s+("(?:[^"\\]|\\.)*")\s*$')


class PublicationError(ValueError):
    """Required publication resources are missing, unresolved, or unconfigured."""


class _ResourceTreeBuilder(ET.TreeBuilder):
    def doctype(self, name, public_id, system_id):
        raise PublicationError('4.6 发布元数据资源不允许声明实体')


def _field_error(name, reason):
    return PublicationError(f'4.6 发布元数据：{_FIELDS[name]}{reason}；请使用官方已配置的发布模板')


def _validate_publication(values):
    for name in _FIELDS:
        variants = values.get(name, ())
        if not variants:
            raise _field_error(name, '缺失')
        for value in variants:
            if value is None or value.strip().startswith('@'):
                raise _field_error(name, '资源引用无法解析或资源值无效')
            if not value.strip() or _PLACEHOLDER.search(value):
                raise _field_error(name, '未配置')
            if name == 'elfin_appid':
                # Avoid an unbounded integer conversion; Java parses a signed long.
                decimal = value.lstrip('0')
                if (not re.fullmatch(r'[0-9]+', value) or not decimal or len(decimal) > 19
                        or int(decimal) > _MAX_APP_ID):
                    raise _field_error(name, '必须为正十进制整数且在有效范围内')


def validate_decoded_publication(root: Path) -> None:
    """Validate default XML strings and every override in a decoded template.

    Local string aliases are checked against all their supplied variants. Missing
    defaults, duplicate definitions, cycles, and unsupported references fail
    closed instead of guessing Android's resource configuration selection.
    """
    definitions, defaults = {}, set()
    total_bytes, file_count = 0, 0
    try:
        resource_root = Path(root) / 'res'
        for directory in resource_root.glob('values*'):
            if not directory.is_dir():
                continue
            for path in directory.glob('*.xml'):
                file_count += 1
                if file_count > _MAX_XML_FILES:
                    raise PublicationError('4.6 发布元数据资源文件数量超过限制')
                with path.open('rb') as source:
                    data = source.read(_MAX_XML_BYTES + 1)
                total_bytes += len(data)
                if len(data) > _MAX_XML_BYTES or total_bytes > _MAX_XML_TOTAL_BYTES:
                    raise PublicationError('4.6 发布元数据资源大小超过限制')
                document = ET.fromstring(data, parser=ET.XMLParser(target=_ResourceTreeBuilder()))
                if document.tag != 'resources':
                    raise PublicationError('4.6 发布元数据资源 XML 无效')
                for node in document:
                    if node.tag != 'string' and not (node.tag == 'item' and node.get('type') == 'string'):
                        continue
                    name = node.get('name')
                    if not name:
                        continue
                    value = ''.join(node.itertext())
                    if len(value) >= 2 and value[0] == value[-1] == '"':
                        value = value[1:-1]
                    definitions.setdefault(name, {}).setdefault(directory.name, []).append(value)
                    if directory.name == 'values':
                        defaults.add(name)
    except (OSError, ET.ParseError, ValueError) as exc:
        if isinstance(exc, PublicationError):
            raise
        raise PublicationError('无法读取 4.6 发布元数据资源 XML') from None

    resolved = {}

    def resolve(name, visited=()):
        if name in visited or len(visited) >= 64 or name not in defaults:
            return {None}
        if name in resolved:
            return resolved[name]
        variants = definitions.get(name, {})
        results = set()
        for entries in variants.values():
            if len(entries) != 1:
                return {None}
            value = entries[0]
            alias = _ALIAS.fullmatch(value)
            if alias:
                results.update(resolve(alias[1], (*visited, name)))
            elif value.strip().startswith('@'):
                results.add(None)
            else:
                results.add(value)
        resolved[name] = results
        return results

    _validate_publication({name: resolve(name) if name in defaults else [] for name in _FIELDS})


def validate_aapt_publication(text: str) -> None:
    """Validate exact value entries from ``aapt dump --values resources``.

    ``spec resource`` declarations carry no values and are ignored. Each actual
    entry must have its own following literal string; references are not guessed.
    """
    if not isinstance(text, str) or len(text) > _MAX_DUMP_CHARACTERS:
        raise PublicationError('4.6 发布元数据资源转储无效或超过大小限制')
    values = {name: [] for name in _FIELDS}
    pending = None
    for line in text.splitlines():
        entry = _RESOURCE.match(line)
        if entry:
            if pending:
                values[pending].append(None)
            resource_type, name, description = entry.groups()
            pending = name if resource_type == 'string' and name in _FIELDS else None
            if pending and not re.search(r'\bt=0x03\b', description):
                values[pending].append(None)
                pending = None
            continue
        if pending and line.strip():
            literal = _STRING.fullmatch(line)
            try:
                value = json.loads(literal[1]) if literal else None
            except (ValueError, UnicodeError):
                value = None
            values[pending].append(value)
            pending = None
    if pending:
        values[pending].append(None)
    _validate_publication(values)
