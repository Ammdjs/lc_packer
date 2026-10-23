"""Identify pinned runtime code and asset layouts without executing their code."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import zipfile


V46_PROFILE = 'assistant-4.6-eflc'
_PROFILES_PATH = Path(__file__).resolve().parent / 'data' / 'runtime_profiles.json'
_MAX_METADATA_BYTES = 256 * 1024
_MAX_CODE_MEMBER_BYTES = 128 * 1024**2
_MAX_CODE_BYTES = 512 * 1024**2
_CODE_SUFFIXES = frozenset(('.dex', '.so', '.jar', '.jarx', '.apk'))
_CODE_CONTAINERS = frozenset(('assets/daemonclient.zip',))
_NATIVE_EXECUTABLES = frozenset((
    'res/raw/elfinject_x86', 'res/raw/elfinject_arm',
    *('assets/inject/' + abi + '/inject' for abi in ('x86', 'armeabi-v7a', 'arm64-v8a')),
    *('assets/injectmodifycapturemode/lowerthanandroid9/' + abi + '/inject7'
      for abi in ('x86', 'x86_64', 'armeabi-v7a', 'arm64-v8a')),
    *('assets/injectmodifycapturemode/higherthanandroid9/' + abi + '/inject9'
      for abi in ('x86', 'x86_64')),
))
_PROJECT_ASSETS = frozenset(('assets/out_script.lc',
    *('assets/script.' + suffix for suffix in ('lc', 'prop', 'atc', 'uip', 'ui', 'uis', 'rtd', 'info'))))
_EXECUTABLE_MAGICS = (b'\x7fELF', b'dex\n', b'cdex', b'PK\x03\x04', b'PK\x05\x06',
                      b'PK\x07\x08', b'MZ', b'#!', b'\xca\xfe\xba\xbe')
_ID = re.compile(r'[a-z0-9]+(?:[.-][a-z0-9]+)*')
_SHA256 = re.compile(r'[0-9a-f]{64}')


class RuntimeProfileError(ValueError):
    """The trusted runtime inventory cannot be read or validated safely."""


def _safe_path(value):
    return (isinstance(value, str) and 0 < len(value) <= 512
            and not value.startswith('/') and not any(character in value for character in ('\\', ':', '\0'))
            and all(part not in ('', '.', '..') for part in value.split('/')))


def is_runtime_code(path: str) -> bool:
    """Include executable archives used by the daemon and event-service loaders."""
    return (PurePosixPath(path).suffix.casefold() in _CODE_SUFFIXES
            or path.casefold() in _CODE_CONTAINERS or path.casefold() in _NATIVE_EXECUTABLES)


def _load_profiles():
    try:
        with _PROFILES_PATH.open('rb') as source:
            data = source.read(_MAX_METADATA_BYTES + 1)
        if len(data) > _MAX_METADATA_BYTES:
            raise RuntimeProfileError('运行时配置目录超过大小限制')
        catalog = json.loads(data)
    except (OSError, UnicodeError, ValueError) as exc:
        raise RuntimeProfileError('无法读取可信运行时配置目录') from exc
    if not isinstance(catalog, dict) or type(catalog.get('schema_version')) is not int or catalog['schema_version'] != 1:
        raise RuntimeProfileError('运行时配置目录版本无效')
    profiles = catalog.get('profiles')
    if not isinstance(profiles, list) or not 1 <= len(profiles) <= 16:
        raise RuntimeProfileError('运行时配置目录必须包含有限的配置列表')
    identifiers = set()
    for profile in profiles:
        if not isinstance(profile, dict):
            raise RuntimeProfileError('运行时配置条目无效')
        identifier = profile.get('id')
        if not isinstance(identifier, str) or not _ID.fullmatch(identifier) or identifier in identifiers:
            raise RuntimeProfileError('运行时配置标识无效或重复')
        identifiers.add(identifier)
        assets = profile.get('required_assets')
        if (not isinstance(assets, list) or not 1 <= len(assets) <= 64
                or any(not _safe_path(path) or not path.startswith('assets/') for path in assets)
                or len({path.casefold() for path in assets}) != len(assets)):
            raise RuntimeProfileError('运行时脚本资源布局无效')
        code = profile.get('code')
        if not isinstance(code, list) or not 1 <= len(code) <= 512:
            raise RuntimeProfileError('运行时代码清单无效')
        paths, total = set(), 0
        for entry in code:
            if not isinstance(entry, dict):
                raise RuntimeProfileError('运行时代码指纹条目无效')
            path, size, digest = entry.get('path'), entry.get('size'), entry.get('sha256')
            if (not _safe_path(path) or not is_runtime_code(path)
                    or path.casefold() in paths or type(size) is not int or not 0 < size <= _MAX_CODE_MEMBER_BYTES
                    or not isinstance(digest, str) or not _SHA256.fullmatch(digest)):
                raise RuntimeProfileError('运行时代码路径、大小或 SHA-256 无效')
            paths.add(path.casefold())
            total += size
        if total > _MAX_CODE_BYTES:
            raise RuntimeProfileError('运行时代码总大小超过限制')
    return tuple(profiles)


def _code_digest(archive, entry):
    digest, remaining = hashlib.sha256(), entry.file_size
    try:
        with archive.open(entry) as source:
            while remaining:
                chunk = source.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise RuntimeProfileError('运行时代码内容长度无效')
                digest.update(chunk)
                remaining -= len(chunk)
            if source.read(1):
                raise RuntimeProfileError('运行时代码内容超过声明大小')
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile, NotImplementedError) as exc:
        raise RuntimeProfileError('无法读取运行时代码指纹') from exc
    return digest.hexdigest()


def classify_runtime(archive: zipfile.ZipFile, members: dict[str, zipfile.ZipInfo]) -> str:
    """Match all code entries and required asset names against the bundled pins.

    ``members`` must already have passed the shared ZIP inventory validation.
    Project payload bytes and packaging/signature metadata do not identify code.
    """
    profiles = _load_profiles()
    code = {entry.filename: entry for entry in members.values()
            if not entry.is_dir() and is_runtime_code(entry.filename)}
    candidates = []
    for profile in profiles:
        if set(code) != {entry['path'] for entry in profile['code']}:
            continue
        if any(code[entry['path']].file_size != entry['size'] for entry in profile['code']):
            continue
        if any(path.casefold() not in members or members[path.casefold()].is_dir()
               or members[path.casefold()].filename != path for path in profile['required_assets']):
            continue
        candidates.append(profile)
    if not candidates:
        return 'unknown'
    # Android loaders also execute suffixless ELF files and opaque containers.
    # Reject newly added executable data even when its filename hides the type;
    # project attachments remain mutable and are checked separately by builds.
    try:
        for entry in members.values():
            if entry.is_dir() or entry.filename in code or entry.filename.casefold() in _PROJECT_ASSETS:
                continue
            with archive.open(entry) as source:
                header = source.read(4)
            if header.startswith(_EXECUTABLE_MAGICS):
                return 'unknown'
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile, NotImplementedError) as exc:
        raise RuntimeProfileError('无法检查运行时附加代码') from exc
    digests = {name: _code_digest(archive, entry) for name, entry in code.items()}
    matches = [profile['id'] for profile in candidates
               if all(digests[entry['path']] == entry['sha256'] for entry in profile['code'])]
    return matches[0] if len(matches) == 1 else 'unknown'
