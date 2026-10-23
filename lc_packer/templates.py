"""Inventory APK-like ZIP templates without extracting their contents."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import zipfile

from .project import _open_archive, _validated_members
from .runtime_profiles import RuntimeProfileError, V46_PROFILE, classify_runtime


class TemplateError(ValueError):
    """The selected file is not a usable or safely inspectable APK template."""


def supported_format_pair(template_header: bytes | TemplateInfo, compiled_header: bytes) -> bool:
    """Current packer acceptance policy; matching headers do not prove execution."""
    if isinstance(template_header, TemplateInfo):
        if template_header.runtime_profile == V46_PROFILE:
            return compiled_header.startswith(b"eflc")
        template_header = template_header.payload_header
    return template_header.startswith(b"\x0a\x14") and compiled_header.startswith(b"\x0a\x14")


@dataclass(frozen=True, slots=True)
class TemplateInfo:
    path: Path
    abis: tuple[str, ...]
    script_assets: tuple[str, ...]
    payload_header: bytes
    runtime_profile: str = "unknown"
    template_sha256: str = ""


def inspect_template(path: Path) -> TemplateInfo:
    """Report the architecture and script placeholders of an APK or APKM ZIP."""
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise TemplateError(f"Cannot open template: {path}") from exc
    with _open_archive(data, TemplateError) as archive:
        members = _validated_members(archive, TemplateError, max_expanded_bytes=None)
        if "androidmanifest.xml" not in members or "classes.dex" not in members:
            raise TemplateError("Template requires AndroidManifest.xml and classes.dex")
        try:
            runtime_profile = classify_runtime(archive, members)
        except RuntimeProfileError as exc:
            raise TemplateError(str(exc)) from exc
        abis = {
            parts[1]
            for info in members.values()
            if not info.is_dir()
            for parts in [info.filename.split("/")]
            if len(parts) == 3 and parts[0].casefold() == "lib" and parts[2].casefold().endswith(".so")
        }
        script_assets = sorted(
            (
                info.filename
                for info in members.values()
                if not info.is_dir()
                and info.filename.casefold().startswith("assets/")
                and info.filename.count("/") == 1
                and (
                    info.filename.split("/", 1)[1].casefold().startswith("script.")
                    or info.filename.split("/", 1)[1].casefold() == "out_script.lc"
                )
            ),
            key=str.casefold,
        )
        payload = members.get("assets/script.lc") or members.get("assets/out_script.lc")
        if payload is None:
            header = b""
        else:
            try:
                with archive.open(payload) as member:
                    header = member.read(4)
            except (OSError, RuntimeError, ValueError, zipfile.BadZipFile, NotImplementedError) as exc:
                raise TemplateError("Cannot read template payload header") from exc
    return TemplateInfo(path, tuple(sorted(abis, key=str.casefold)), tuple(script_assets), header,
                        runtime_profile=runtime_profile,
                        template_sha256=hashlib.sha256(data).hexdigest())
