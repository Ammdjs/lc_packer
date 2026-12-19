"""Validated metadata and resource lookup for the packaged runtime templates."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile

from .runtime import application_root


DEFAULT_TEMPLATE_ID = 'root-510'
_PACKAGE_DIR = Path(__file__).resolve().parent
_CATALOG_PATH = _PACKAGE_DIR / 'data' / 'templates_catalog.json'
_TEMPLATES_DIR = _PACKAGE_DIR / 'assets' / 'templates'
_RELATIVE_DIR = Path('lc_packer/assets/templates')
_ID = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')
_FILE = re.compile(r'[a-z0-9][a-z0-9._-]*\.apk')
_SHA256 = re.compile(r'[0-9a-f]{64}')
_ABI = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*')


class TemplateError(ValueError):
    """The selected file is not a usable or safely inspectable APK template."""


def templates_directory() -> Path:
    """Location shown to the user, independent of the one-file extraction path."""
    if getattr(sys, 'frozen', False):
        return application_root() / _RELATIVE_DIR
    return _TEMPLATES_DIR


def load_templates() -> tuple[dict, ...]:
    """Read fresh catalog metadata and reject invalid or ambiguous entries."""
    try:
        catalog = json.loads(_CATALOG_PATH.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError) as exc:
        raise TemplateError('无法读取内置模板目录') from exc
    rows = catalog.get('templates') if isinstance(catalog, dict) else None
    if not isinstance(rows, list) or not rows:
        raise TemplateError('内置模板目录必须包含模板列表')
    ids, files = set(), set()
    for row in rows:
        if not isinstance(row, dict):
            raise TemplateError('内置模板目录条目无效')
        template_id, filename, digest = row.get('id'), row.get('file'), row.get('sha256')
        if not isinstance(template_id, str) or not _ID.fullmatch(template_id):
            raise TemplateError('内置模板标识无效')
        if not isinstance(filename, str) or not _FILE.fullmatch(filename):
            raise TemplateError('内置模板文件名必须是安全的 APK 文件名')
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise TemplateError('内置模板 SHA-256 无效')
        if template_id in ids or filename.casefold() in files:
            raise TemplateError('内置模板目录存在重复标识或文件名')
        if type(row.get('size')) is not int or row['size'] <= 0 or type(row.get('verified')) is not bool:
            raise TemplateError('内置模板大小或验证状态无效')
        if any(not isinstance(row.get(field), str) or not row[field].strip()
               for field in ('label', 'description', 'format')):
            raise TemplateError('内置模板说明或格式无效')
        abis = row.get('abis')
        if not isinstance(abis, list) or any(not isinstance(abi, str) or not _ABI.fullmatch(abi) for abi in abis):
            raise TemplateError('内置模板架构列表无效')
        ids.add(template_id)
        files.add(filename.casefold())
    return tuple(rows)


def _check_location(path: Path) -> None:
    """Do not follow links or junctions in the managed template tree."""
    for part in (path.parent.parent.parent, path.parent.parent, path.parent, path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise TemplateError(f'内置模板路径含链接或重解析点，请使用实际目录和文件。路径为 {part}')


def _check_digest(path: Path, row: dict, size: int, digest: str) -> None:
    if size != row['size'] or digest != row['sha256']:
        raise TemplateError(f'内置模板大小或 SHA-256 校验失败。请移走冲突文件后重新选择模板。路径为 {path}')


def _verify_file(path: Path, row: dict) -> None:
    if not path.is_file():
        raise TemplateError(f'内置模板文件缺失或不是普通文件。路径为 {path}')
    with path.open('rb') as handle:
        size = os.fstat(handle.fileno()).st_size
        digest = hashlib.file_digest(handle, 'sha256').hexdigest() if size == row['size'] else ''
    _check_digest(path, row, size, digest)


def _install_missing(path: Path, row: dict) -> None:
    """Publish only a verified, complete APK, never replacing another file."""
    source = _TEMPLATES_DIR / row['file']
    _check_location(source)
    path.parent.mkdir(parents=True, exist_ok=True)
    _check_location(path)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix='.lc-') as staging:
        temp = Path(staging) / row['file']
        shutil.copyfile(source, temp)
        _verify_file(temp, row)
        try:
            # Windows rename and POSIX link both fail if the name exists.
            if os.name == 'nt':
                temp.rename(path)
            else:
                os.link(temp, path)
        except FileExistsError:
            pass  # A concurrent launch won the race. Verify its file below.


def template_path(template_id: str) -> Path:
    """Resolve and verify the persistent copy, restoring a missing bundled APK."""
    row = next((item for item in load_templates() if item['id'] == template_id), None)
    if row is None:
        raise TemplateError(f'未知内置模板：{template_id}')
    path = templates_directory() / row['file']
    try:
        _check_location(path)
        if getattr(sys, 'frozen', False) and not path.exists():
            _install_missing(path, row)
            _check_location(path)
        _verify_file(path, row)
    except OSError as exc:
        raise TemplateError(f'无法读取或补齐内置模板，请检查目录权限。路径为 {path}。{exc}') from exc
    return path


def _entry_for_path(path: Path) -> dict | None:
    if path.parent != templates_directory():
        return None
    return next((row for row in load_templates() if row['file'] == path.name.casefold()), None)


def template_setting(value: str, *, saving: bool = False) -> str:
    """Only portable references, our own folder and old PyInstaller paths are built-ins."""
    if not value:
        return value
    path = Path(value.replace('\\', '/'))
    parent = path.parent
    legacy = (tuple(part.casefold() for part in parent.parts[-3:]) == _RELATIVE_DIR.parts
              and re.fullmatch(r'_MEI[0-9]+', parent.parents[2].name, re.IGNORECASE))
    if parent == _RELATIVE_DIR or legacy:
        path = templates_directory() / path.name
    row = _entry_for_path(path)
    if row is None:
        return value
    if saving:
        return (_RELATIVE_DIR / row['file']).as_posix()
    return str(template_path(row['id']))


def read_template(path: Path) -> tuple[bytes, str]:
    """Pin the bytes actually inspected, including direct paths entered in the form."""
    row = _entry_for_path(path.absolute())
    if row is not None:
        _check_location(path.absolute())
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if row is not None:
        _check_digest(path, row, len(data), digest)
    return data, digest
