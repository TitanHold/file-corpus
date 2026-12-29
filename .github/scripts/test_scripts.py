#!/usr/bin/env python3
"""Regression tests for repository scripts in TitanHold/file-corpus."""
from __future__ import annotations

import email.header
import email.message
import gzip
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _load_module(name: str, rel_path: str):
    path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestCorpusScripts(unittest.TestCase):
    def test_trees_diff_ignores_git_and_pycache(self) -> None:
        cc = _load_module("config_edge_crosscheck_tools", "text/config-edge/crosscheck_tools.py")
        with tempfile.TemporaryDirectory() as tmp:
            left = pathlib.Path(tmp) / "left"
            right = pathlib.Path(tmp) / "right"
            for base, tag in ((left, b"a"), (right, b"b")):
                (base / "src" / "__pycache__").mkdir(parents=True)
                (base / ".git").mkdir(parents=True)
                (base / "src" / "hello.py").write_text("print('hi')\n", encoding="utf-8")
                (base / "src" / "__pycache__" / "hello.cpython-313.pyc").write_bytes(tag)
                (base / "src" / "extra.pyo").write_bytes(tag)
                (base / ".git" / "HEAD").write_bytes(tag)
            self.assertEqual(cc._trees_diff(str(left), str(right)), "")

            (right / "src" / "hello.py").write_text("print('bye')\n", encoding="utf-8")
            diff = cc._trees_diff(str(left), str(right))
            self.assertIn("src/hello.py", diff)

    def test_compare_rebuild_gzip_and_porcelain(self) -> None:
        cr = _load_module("compare_rebuild", ".github/scripts/compare_rebuild.py")
        a = gzip.compress(b"corpus-test-payload", compresslevel=1, mtime=0)
        b = gzip.compress(b"corpus-test-payload", compresslevel=9, mtime=0)
        self.assertTrue(cr.same_gzip(a, b))

        c = gzip.compress(b"different-payload", compresslevel=9, mtime=0)
        self.assertFalse(cr.same_gzip(a, c))

        parsed = cr.parse_porcelain_z(b" M a.txt\x00R  new.txt\x00old.txt\x00")
        self.assertEqual(parsed, [(" M", "a.txt"), ("R ", "new.txt")])

    def test_email_build_corpus_fails_fast_on_windows_without_deleting_formats(self) -> None:
        for mod_name, rel_path in (
            ("enron_mini_build_corpus", "email/enron-mini/build_corpus.py"),
            ("mime_edge_build_corpus", "email/mime-edge/build_corpus.py"),
        ):
            with self.subTest(script=rel_path), tempfile.TemporaryDirectory() as tmp:
                tmp_path = pathlib.Path(tmp)
                formats_dir = tmp_path / "formats"
                formats_dir.mkdir()
                sentinel = formats_dir / "sentinel.txt"
                sentinel.write_text("keep-me", encoding="utf-8")

                # 1. In-process check (runs identically on Linux CI and Windows):
                mod = _load_module(mod_name, rel_path)
                with mock.patch.object(mod, "OUT", str(formats_dir)), mock.patch.object(
                    mod.os, "name", "nt"
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        mod.main()
                    self.assertNotEqual(ctx.exception.code, 0)
                    self.assertTrue(sentinel.exists(), f"{rel_path} deleted {formats_dir} on Windows")

                # 2. Isolated subprocess check simulating `os.name == 'nt'` CLI execution:
                copied_script = tmp_path / "build_corpus.py"
                shutil.copy2(REPO_ROOT / rel_path, copied_script)
                runner = (
                    "import os, runpy, sys; "
                    "os.name = 'nt'; "
                    "sys.argv = [sys.argv[1]]; "
                    "runpy.run_path(sys.argv[1], run_name='__main__')"
                )
                proc = subprocess.run(
                    [sys.executable, "-c", runner, str(copied_script)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(proc.returncode, 0)
                self.assertTrue(sentinel.exists(), f"{rel_path} subprocess deleted {formats_dir}")

                # 3. Direct native Windows CLI invocation check:
                if os.name == "nt":
                    native_proc = subprocess.run(
                        [sys.executable, "-I", str(REPO_ROOT / rel_path)],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertNotEqual(native_proc.returncode, 0)
                    self.assertTrue((REPO_ROOT / rel_path).parent.joinpath("formats", "maildir.tar.gz").exists())

    def test_mime_edge_envelope_from_handles_header_object(self) -> None:
        mod = _load_module("mime_edge_build_corpus_hdr", "email/mime-edge/build_corpus.py")
        msg = email.message.Message()
        msg["From"] = email.header.Header("Avery Québec <avery@example.com>", "utf-8")
        msg["Date"] = "Thu, 01 Jan 2026 00:00:00 +0000"
        with mock.patch.object(mod.email, "message_from_bytes", return_value=msg):
            sender, ts = mod.envelope_from(b"From: dummy\r\nDate: Thu, 01 Jan 2026 00:00:00 +0000\r\n\r\nhi\r\n")
        self.assertEqual(sender, "avery@example.com")
        self.assertEqual(ts, 1767225600.0)


if __name__ == "__main__":
    unittest.main()
