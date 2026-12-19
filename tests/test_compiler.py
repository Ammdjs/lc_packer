"""Behavior checks for explicit and manually captured compiler artifacts."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from lc_packer.app import capture_from_settings
from lc_packer.compiler import (
    CaptureCancelled,
    CaptureTimeout,
    CompilerUnavailable,
    ManualCaptureSession,
    compile_source,
    load_precompiled,
)


class CompilerArtifactTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lc = self.root / "compile.lc"
        self.output = self.root / "snapshots"
        self.output.mkdir()

    def test_explicit_precompiled_file_is_fingerprinted_and_labeled(self) -> None:
        self.lc.write_bytes(b"compiled bytes")

        artifact = load_precompiled(self.lc)

        self.assertEqual(artifact.path, self.lc)
        self.assertEqual(artifact.sha256, "c1808bc6559670d5e436d48975dc8f1991da1e72fc0c5a5b74178d5451fae55a")
        self.assertEqual(artifact.mode, "precompiled")

    def test_precompiled_missing_and_empty_files_fail(self) -> None:
        with self.assertRaises(CompilerUnavailable):
            load_precompiled(self.lc)
        self.lc.touch()
        with self.assertRaises(CompilerUnavailable):
            load_precompiled(self.lc)

    def test_precompiled_read_is_bounded(self) -> None:
        self.lc.write_bytes(b"six!!!")
        with self.assertRaises(CompilerUnavailable):
            load_precompiled(self.lc, max_bytes=5)

    def test_source_compilation_explains_missing_capability(self) -> None:
        with self.assertRaisesRegex(CompilerUnavailable, "stable callable compiler CLI/API"):
            compile_source(self.root / "project.mqb")

    def test_stale_existing_file_times_out_without_snapshot(self) -> None:
        self.lc.write_bytes(b"stale")
        capture = ManualCaptureSession(self.lc, self.output)

        with self.assertRaises(CaptureTimeout):
            capture.wait(timeout_seconds=0.06, poll_interval=0.01)

        self.assertEqual(list(self.output.iterdir()), [])

    def test_capture_session_cannot_report_same_payload_twice(self) -> None:
        capture = ManualCaptureSession(self.lc, self.output)
        self.lc.write_bytes(b"fresh")
        capture.wait(timeout_seconds=1, poll_interval=0.01)
        with self.assertRaises(CompilerUnavailable):
            capture.wait(timeout_seconds=0.05, poll_interval=0.01)
        self.assertEqual(len(list(self.output.iterdir())), 1)

    def test_nonfinite_capture_parameters_fail_without_polling(self) -> None:
        cancelled = threading.Event()
        cancelled.set()
        for timeout, interval in ((float("nan"), 0.1), (float("inf"), 0.1), (1, float("nan")), (1, float("inf"))):
            capture = ManualCaptureSession(self.lc, self.output)
            with self.assertRaisesRegex(CompilerUnavailable, "finite"):
                capture.wait(timeout_seconds=timeout, poll_interval=interval, cancel_event=cancelled)

    def test_new_file_after_start_is_snapshotted_with_manual_label(self) -> None:
        capture = ManualCaptureSession(self.lc, self.output)
        writer = threading.Thread(target=self._write_after_delay, args=(b"new LC",))
        writer.start()
        self.addCleanup(writer.join)

        artifact = capture.wait(timeout_seconds=1, poll_interval=0.01)

        self.assertEqual(artifact.mode, "manual-capture")
        self.assertEqual(artifact.sha256, hashlib.sha256(b"new LC").hexdigest())
        self.assertEqual(artifact.path.parent, self.output)
        self.assertEqual(artifact.path.read_bytes(), b"new LC")
        self.assertFalse(artifact.path.stat().st_mode & stat.S_IWRITE)
        self.lc.write_bytes(b"later change")
        self.assertEqual(artifact.path.read_bytes(), b"new LC")

    def test_changed_existing_bytes_are_captured_without_overwriting_prior_snapshot(self) -> None:
        self.lc.write_bytes(b"old")
        prior = self.output / "prior.lc"
        prior.write_bytes(b"keep")
        capture = ManualCaptureSession(self.lc, self.output)
        writer = threading.Thread(target=self._write_after_delay, args=(b"changed",))
        writer.start()
        self.addCleanup(writer.join)

        artifact = capture.wait(timeout_seconds=1, poll_interval=0.01)

        self.assertEqual(artifact.path.read_bytes(), b"changed")
        self.assertEqual(prior.read_bytes(), b"keep")

    def test_recompiling_identical_bytes_produces_a_new_snapshot_each_session(self) -> None:
        self.lc.write_bytes(b"same")
        results = []
        for _ in range(2):
            os.utime(self.lc, (1000000000, 1000000000))
            capture = ManualCaptureSession(self.lc, self.output)
            self.lc.write_bytes(b"same")
            results.append(capture.wait(timeout_seconds=0.3, poll_interval=0.01))
        self.assertNotEqual(results[0].path, results[1].path)
        for artifact in results:
            self.assertEqual(artifact.path.read_bytes(), b"same")
            self.assertEqual(artifact.sha256, hashlib.sha256(b"same").hexdigest())

    def test_replacement_with_preserved_timestamp_and_bytes_is_captured(self) -> None:
        self.lc.write_bytes(b"same")
        info = self.lc.stat()
        capture = ManualCaptureSession(self.lc, self.output)
        other = self.root / "new.lc"
        other.write_bytes(b"same")
        os.utime(other, ns=(info.st_atime_ns, info.st_mtime_ns))
        other.replace(self.lc)
        result = capture.wait(timeout_seconds=0.3, poll_interval=0.01)
        self.assertEqual(result.path.read_bytes(), b"same")

    def test_changed_bytes_count_even_with_unchanged_size_and_timestamp(self) -> None:
        self.lc.write_bytes(b"old")
        info = self.lc.stat()
        capture = ManualCaptureSession(self.lc, self.output)
        self.lc.write_bytes(b"new")
        os.utime(self.lc, ns=(info.st_atime_ns, info.st_mtime_ns))
        result = capture.wait(timeout_seconds=0.3, poll_interval=0.01)
        self.assertEqual(result.path.read_bytes(), b"new")

    def test_temporary_writer_lock_resets_stability_until_a_complete_read(self) -> None:
        capture = ManualCaptureSession(self.lc, self.output)
        self.lc.write_bytes(b"partial")
        real_open = Path.open
        reads = 0
        def busy(path, *args, **kwargs):
            nonlocal reads
            if path == self.lc and args == ("rb",):
                reads += 1
                if reads == 2:
                    raise PermissionError("in use")
                if reads == 4:
                    self.lc.write_bytes(b"complete")
            return real_open(path, *args, **kwargs)
        with patch.object(Path, "open", busy):
            result = capture.wait(timeout_seconds=0.5, poll_interval=0.01)
        self.assertEqual(result.path.read_bytes(), b"complete")

    def test_capture_logs_selected_path_before_identical_rewrite(self) -> None:
        directory = self.root / "助手-3.7.2-纯净版"
        directory.mkdir()
        exe = directory / "手机助手.exe"
        exe.touch()
        selected = directory / "compile.lc"
        selected.write_bytes(b"selected")
        os.utime(selected, (1000000000, 1000000000))
        settings = {"assistant": exe.as_posix(), "workspace": str(self.root)}
        def ready(message):
            self.assertIn(str(selected), message)
            self.lc.write_bytes(b"wrong assistant")
            selected.write_bytes(b"selected")
        result = capture_from_settings(settings, timeout=1, log=ready)
        self.assertEqual(result.path.read_bytes(), b"selected")
        self.assertEqual(result.path.parent, self.root / "captures")

    def test_invalid_exe_cannot_silently_monitor_parent_directory(self) -> None:
        for path in (self.root, self.root / "missing.exe"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "助手.*EXE"):
                capture_from_settings({"assistant": str(path), "workspace": str(self.root)}, timeout=0)

    def capture_script(self, write):
        exe = self.root / "助手.exe"
        exe.touch()
        settings = {"assistant": str(exe), "workspace": str(self.root)}
        return capture_from_settings(settings, timeout=1, log=lambda _: write())

    def test_capture_reports_only_the_rewritten_mq_under_selected_assistant(self):
        folder = self.root / "Script" / "新建文件夹"
        folder.mkdir(parents=True)
        source = folder / "测试(123).MQ"
        source.write_bytes(b"same")
        self.lc.write_bytes(b"same LC")
        for path in (source, self.lc):
            os.utime(path, (1000000000, 1000000000))
        (folder / "other.mq").write_bytes(b"unchanged")
        def rewrite():
            source.write_bytes(b"same")
            source.with_suffix(".prop").write_bytes(b"prop")
            source.with_suffix(".mqb").write_bytes(b"ignore")
            (self.root / "outside.mq").write_bytes(b"wrong")
            self.lc.write_bytes(b"same LC")
        result = self.capture_script(rewrite)
        self.assertEqual(getattr(result, "source_path", None), source)
        self.assertEqual(result.path.read_bytes(), b"same LC")

    def test_no_guess_from_stale_ambiguous_late_or_empty_mq(self):
        folder = self.root / "Script"
        folder.mkdir()
        source = folder / "one.mq"
        source.write_bytes(b"old")
        for case in ("unmodified", "multiple", "late", "early", "empty"):
            def write():
                if case != "unmodified":
                    source.write_bytes(b"" if case == "empty" else case.encode())
                if case == "multiple":
                    (folder / "two.mq").write_bytes(b"other")
                self.lc.write_bytes(case.encode())
                if case in ("late", "early"):
                    stamp = self.lc.stat().st_mtime_ns + (1_000_000_000 if case == "late" else -6_000_000_000)
                    os.utime(source, ns=(stamp, stamp))
            with self.subTest(case=case):
                result = self.capture_script(write)
                self.assertIsNone(result.source_path)
                self.assertEqual(result.path.read_bytes(), case.encode())

    def test_missing_script_directory_does_not_prevent_capture(self):
        result = self.capture_script(lambda: self.lc.write_bytes(b"lc"))
        self.assertIsNone(result.source_path)
        self.assertEqual(result.path.read_bytes(), b"lc")

    def test_first_script_can_create_the_script_directory(self):
        source = self.root / "Script" / "first.mq"
        def create():
            source.parent.mkdir()
            source.write_bytes(b"first")
            self.lc.write_bytes(b"lc")
        self.assertEqual(self.capture_script(create).source_path, source)

    def test_incomplete_script_scan_never_implies_a_unique_match(self):
        source = self.root / "Script" / "first.mq"
        source.parent.mkdir()
        def create():
            source.write_bytes(b"first")
            self.lc.write_bytes(b"lc")
        with patch("lc_packer.compiler.os.scandir", side_effect=PermissionError("locked")):
            result = self.capture_script(create)
        self.assertIsNone(result.source_path)
        self.assertEqual(result.path.read_bytes(), b"lc")

    def test_timeout_distinguishes_missing_and_unmodified_output(self) -> None:
        for state in ("未找到", "未更新"):
            with self.subTest(state=state):
                capture = ManualCaptureSession(self.lc, self.output)
                with self.assertRaises(CaptureTimeout) as error:
                    capture.wait(timeout_seconds=0)
                self.assertIn(str(self.lc), str(error.exception))
                self.assertIn(state, str(error.exception))
                self.lc.write_bytes(b"stale")

        self.assertEqual(list(self.output.iterdir()), [])

    def test_empty_new_file_is_not_captured(self) -> None:
        capture = ManualCaptureSession(self.lc, self.output)
        self.lc.touch()
        with self.assertRaises(CaptureTimeout):
            capture.wait(timeout_seconds=0.05, poll_interval=0.01)

    def test_cancellation_is_explicit_and_creates_no_snapshot(self) -> None:
        capture = ManualCaptureSession(self.lc, self.output)
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(CaptureCancelled):
            capture.wait(timeout_seconds=1, cancel_event=cancelled)
        self.assertEqual(list(self.output.iterdir()), [])

    def _write_after_delay(self, content: bytes) -> None:
        time.sleep(0.025)
        self.lc.write_bytes(content)


if __name__ == "__main__":
    unittest.main()
