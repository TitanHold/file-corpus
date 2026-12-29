#!/usr/bin/env python3
"""Regression tests for repository scripts in TitanHold/file-corpus."""
from __future__ import annotations

import gzip
import importlib.util
import pathlib
import sys
import tempfile
import unittest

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


if __name__ == "__main__":
    unittest.main()
