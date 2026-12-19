"""Proven LC artifact inputs for packaging.

Source compilation is unavailable until a stable callable compiler is found.
Capture can suggest a script from save times in the selected assistant's Script
folder. The caller must still verify that the captured output belongs to it.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path
import stat
from threading import Event, Lock
import time
import uuid


MAX_ARTIFACT_BYTES = 128 * 1024 * 1024
_SOURCE_WINDOW_NS = 5_000_000_000
_MAX_SCRIPT_ENTRIES = 20_000
_FileIdentity = tuple[int, int, int, int]


class CompilerUnavailable(RuntimeError):
    """A compiler output cannot be safely obtained through this adapter."""


class CaptureTimeout(CompilerUnavailable):
    """No fresh, stable LC output appeared before the deadline."""


class CaptureCancelled(CompilerUnavailable):
    """The caller cancelled a manual capture session."""


class _ArtifactBusy(CompilerUnavailable):
    """The writer may still have exclusive access to the file."""


@dataclass(frozen=True, slots=True)
class CompiledScript:
    path: Path
    sha256: str
    mode: str
    source_path: Path | None = None


def compile_source(source_path: Path) -> CompiledScript:
    """Reject automatic compilation until a callable compiler is validated."""
    raise CompilerUnavailable(
        f"Cannot compile {Path(source_path)}: no stable callable compiler CLI/API "
        "has been validated for the installed assistant. Compile manually in "
        "the 3.7.2 assistant and use ManualCaptureSession or load_precompiled."
    )


def _check_limit(max_bytes: int) -> None:
    if max_bytes < 1:
        raise CompilerUnavailable("Artifact size limit must be positive")


def _file_identity(info: os.stat_result) -> _FileIdentity:
    return info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino


def _script_metadata(directory: Path) -> dict[Path, _FileIdentity] | None:
    """List MQ metadata only. An incomplete listing is unsafe for matching."""
    files = {}
    pending = [directory]
    remaining = _MAX_SCRIPT_ENTRIES
    try:
        directory.lstat()
    except FileNotFoundError:
        return {}  # The first debug run can create this folder.
    except OSError:
        return None
    try:
        while pending:
            folder = pending.pop()
            info = folder.lstat()
            if (not stat.S_ISDIR(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                return None
            with os.scandir(folder) as entries:
                for entry in entries:
                    remaining -= 1
                    if remaining < 0:
                        return None
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(Path(entry.path))
                    elif entry.name.casefold().endswith(".mq"):
                        path = Path(entry.path)
                        info = path.lstat()
                        if (stat.S_ISREG(info.st_mode)
                                and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                            files[path] = _file_identity(info)
    except OSError:
        return None
    return files


def _matching_source(directory: Path, before: dict[Path, _FileIdentity] | None, lc_time_ns: int) -> Path | None:
    if before is None:
        return None
    after = _script_metadata(directory)
    if not after:
        return None
    changed = [path for path, identity in after.items() if before.get(path) != identity]
    if len(changed) != 1:
        return None
    path = changed[0]
    size, saved_ns, _, _ = after[path]
    if 0 < size <= MAX_ARTIFACT_BYTES and 0 <= lc_time_ns - saved_ns <= _SOURCE_WINDOW_NS:
        return path
    return None


def _read_candidate(path: Path, max_bytes: int) -> tuple[bytes, _FileIdentity] | None:
    """Read a regular file within a bound, or return None during a file change."""
    try:
        with path.open("rb") as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise CompilerUnavailable(f"Artifact is not a regular file: {path}")
            if before.st_size > max_bytes:
                raise CompilerUnavailable(f"Artifact exceeds {max_bytes} bytes: {path}")
            data = source.read(max_bytes + 1)
            after = os.fstat(source.fileno())
        current = path.stat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        if isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in (32, 33):
            raise _ArtifactBusy(f"LC 正被占用或无读取权限，请关闭占用程序或检查权限后重试。文件路径为 {path}。{exc}") from exc
        raise CompilerUnavailable(f"无法读取 LC 文件 {path}。{exc}") from exc
    if len(data) > max_bytes:
        raise CompilerUnavailable(f"Artifact exceeds {max_bytes} bytes: {path}")
    identity = _file_identity(after)
    if len(data) != before.st_size or _file_identity(before) != identity or identity != _file_identity(current):
        return None
    return data, identity


def load_precompiled(path: Path, *, max_bytes: int = MAX_ARTIFACT_BYTES) -> CompiledScript:
    """Fingerprint one explicit nonempty file, without claiming source compilation."""
    _check_limit(max_bytes)
    path = Path(path)
    observed = _read_candidate(path, max_bytes)
    if observed is None:
        raise CompilerUnavailable(f"Precompiled artifact is missing or changing: {path}")
    data, _ = observed
    if not data:
        raise CompilerUnavailable(f"Precompiled artifact is empty: {path}")
    return CompiledScript(path, hashlib.sha256(data).hexdigest(), "precompiled")


class ManualCaptureSession:
    """Capture a fresh compile.lc created by a caller-managed manual debug run.

    Construct this before starting debug. ``wait`` polls only the selected path,
    accepts new writes or replacements even when bytes match the baseline,
    and copies an independent snapshot into the caller's output directory.
    Optional source matching takes two metadata snapshots, never reads the
    source text and does not operate the assistant or its compiler.
    """

    def __init__(
        self, lc_path: Path, output_dir: Path, *, max_bytes: int = MAX_ARTIFACT_BYTES,
        match_source: bool = False
    ) -> None:
        _check_limit(max_bytes)
        self.lc_path = Path(lc_path)
        self.output_dir = Path(output_dir)
        if self.lc_path.name.casefold() != "compile.lc":
            raise CompilerUnavailable("Manual capture requires an explicitly selected compile.lc path")
        if not self.output_dir.is_dir():
            raise CompilerUnavailable(f"Capture output directory must already exist: {self.output_dir}")
        self._script_dir = self.lc_path.parent / "Script"
        self._scripts = _script_metadata(self._script_dir) if match_source else None
        baseline = _read_candidate(self.lc_path, max_bytes)
        if baseline is None and self.lc_path.exists():
            raise CompilerUnavailable(f"开始捕获时文件仍在变化，请等上次调试完成后重试。文件路径为 {self.lc_path}")
        self._baseline_identity = baseline[1] if baseline else None
        self._baseline_sha256 = hashlib.sha256(baseline[0]).hexdigest() if baseline else None
        self._max_bytes = max_bytes
        self._wait_lock = Lock()
        self._used = False

    def wait(
        self,
        *,
        timeout_seconds: float,
        cancel_event: Event | None = None,
        poll_interval: float = 0.1,
    ) -> CompiledScript:
        """Wait for fresh stable bytes, or raise timeout/cancellation explicitly."""
        if not math.isfinite(timeout_seconds) or not math.isfinite(poll_interval) or timeout_seconds < 0 or poll_interval <= 0:
            raise CompilerUnavailable("Capture timeout and poll interval must be finite; timeout nonnegative and interval positive")
        with self._wait_lock:
            if self._used:
                raise CompilerUnavailable("Capture sessions are one-shot; start a new session before compiling again")
            self._used = True
        deadline = time.monotonic() + timeout_seconds
        previous: tuple[bytes, _FileIdentity] | None = None
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise CaptureCancelled(f"已取消捕获 {self.lc_path}")
            try:
                observed = _read_candidate(self.lc_path, self._max_bytes)
            except _ArtifactBusy:
                # An exclusive writer can temporarily block reads on Windows.
                observed = None
                reason = "文件正在被占用或没有读取权限"
            else:
                if observed is None:
                    reason = "文件仍在写入" if self.lc_path.exists() else "未找到文件"
            if observed is None:
                previous = None
            else:
                data, identity = observed
                if not data:
                    reason = "文件为空"
                    previous = None
                # A deterministic compile can rewrite identical bytes. Only skip
                # a candidate if neither file metadata nor its payload changed.
                elif (identity == self._baseline_identity
                      and hashlib.sha256(data).hexdigest() == self._baseline_sha256):
                    reason = "文件自开始捕获后未更新"
                    previous = None
                elif previous == observed:
                    source = _matching_source(self._script_dir, self._scripts, identity[1])
                    if cancel_event is not None and cancel_event.is_set():
                        raise CaptureCancelled(f"已取消捕获 {self.lc_path}")
                    return self._snapshot(data, source)
                else:
                    reason = "已检测到写入，文件尚未稳定"
                    previous = observed
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CaptureTimeout(
                    f"捕获超时（{timeout_seconds} 秒），{reason}。监听路径为 {self.lc_path}。"
                    "请核对正在使用的助手 EXE，重新开始捕获后再调试同一工程。"
                )
            delay = min(poll_interval, remaining)
            if cancel_event is None:
                time.sleep(delay)
            elif cancel_event.wait(delay):
                raise CaptureCancelled(f"已取消捕获 {self.lc_path}")

    def _snapshot(self, data: bytes, source: Path | None) -> CompiledScript:
        digest = hashlib.sha256(data).hexdigest()
        for _ in range(3):
            path = self.output_dir / f"capture-{digest[:12]}-{uuid.uuid4().hex}.lc"
            try:
                with path.open("xb") as target:
                    target.write(data)
                    target.flush()
                    os.fsync(target.fileno())
                path.chmod(stat.S_IREAD)
            except FileExistsError:
                continue
            except OSError as exc:
                path.unlink(missing_ok=True)
                raise CompilerUnavailable(f"无法保存捕获的 LC 文件 {path}。{exc}") from exc
            return CompiledScript(path, digest, "manual-capture", source)
        raise CompilerUnavailable(f"Cannot allocate a unique LC snapshot in {self.output_dir}")
