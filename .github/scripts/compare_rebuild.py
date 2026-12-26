#!/usr/bin/env python3
"""compare_rebuild.py: after a corpus build script has run, check that the working tree
matches the commit it was built from.

Usage: python3 .github/scripts/compare_rebuild.py PATH [PATH ...]

Every file under PATH must be byte-identical to HEAD, with one allowance: a gzip or zip
file whose deflate stream differs is accepted when everything it holds is identical
(gzip header and uncompressed bytes; zip entry order, names, timestamps, attributes,
CRCs and contents). Zip-based document formats (.docx, .xlsx, .odt, .ods) count as zip. Different zlib builds (zlib, zlib-ng, Apple's) compress the same
input to different bytes, so the compressed stream alone is not a property of the
build script. For the same reason a .bz2, .xz or .lzma file (libbzip2, liblzma) is
accepted when it decompresses to the same bytes. New, deleted or otherwise changed
files fail.
"""
from __future__ import annotations

import bz2
import gzip
import io
import lzma
import subprocess
import sys
import zipfile


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def gzip_header(data: bytes) -> bytes:
    """Bytes before the deflate stream: fixed header plus FEXTRA/FNAME/FCOMMENT/FHCRC."""
    if data[:3] != b"\x1f\x8b\x08":
        raise ValueError("not a gzip file")
    flags, pos = data[3], 10
    if flags & 0x04:
        pos += 2 + int.from_bytes(data[pos:pos + 2], "little")
    for bit in (0x08, 0x10):
        if flags & bit:
            pos = data.index(b"\0", pos) + 1
    if flags & 0x02:
        pos += 2
    # Byte 8 (XFL) only reports the compression level the encoder used; ignore it.
    return data[:8] + data[9:pos]


def same_gzip(old: bytes, new: bytes) -> bool:
    return gzip_header(old) == gzip_header(new) and gzip.decompress(old) == gzip.decompress(new)


def same_stream(path: str, old: bytes, new: bytes) -> bool:
    if path.endswith(".bz2"):
        return bz2.decompress(old) == bz2.decompress(new)
    fmt = lzma.FORMAT_ALONE if path.endswith(".lzma") else lzma.FORMAT_XZ
    return lzma.decompress(old, format=fmt) == lzma.decompress(new, format=fmt)


GZIP_EXTENSIONS = (".gz", ".tgz", ".svgz", ".mgz")
STREAM_EXTENSIONS = (".bz2", ".xz", ".lzma")
ZIP_EXTENSIONS = (".zip", ".docx", ".xlsx", ".odt", ".ods")
ZIP_FIELDS = ("filename", "date_time", "compress_type", "comment", "extra", "create_system",
              "create_version", "extract_version", "flag_bits", "internal_attr",
              "external_attr", "CRC", "file_size")


def same_zip(old: bytes, new: bytes) -> bool:
    with zipfile.ZipFile(io.BytesIO(old)) as a, zipfile.ZipFile(io.BytesIO(new)) as b:
        if a.comment != b.comment or len(a.infolist()) != len(b.infolist()):
            return False
        for x, y in zip(a.infolist(), b.infolist()):
            if any(getattr(x, f) != getattr(y, f) for f in ZIP_FIELDS):
                return False
            if a.read(x) != b.read(y):
                return False
    return True


def main(paths: list[str]) -> int:
    status = git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *paths)
    entries = [e for e in status.decode("utf-8", "surrogateescape").split("\0") if e]
    failures, equivalent = [], []
    for entry in entries:
        code, path = entry[:2], entry[3:]
        if code != " M":
            failures.append(f"{code.strip() or '?'} {path}: added, deleted or renamed by the rebuild")
            continue
        old = git("show", f"HEAD:{path}")
        with open(path, "rb") as f:
            new = f.read()
        try:
            if path.endswith(GZIP_EXTENSIONS) and same_gzip(old, new):
                equivalent.append(path)
                continue
            if path.endswith(ZIP_EXTENSIONS) and same_zip(old, new):
                equivalent.append(path)
                continue
            if path.endswith(STREAM_EXTENSIONS) and same_stream(path, old, new):
                equivalent.append(path)
                continue
        except (ValueError, OSError, EOFError, zipfile.BadZipFile, lzma.LZMAError) as e:
            failures.append(f"M {path}: could not compare ({e})")
            continue
        failures.append(f"M {path}: content differs from the committed file")

    for path in equivalent:
        print(f"same content, different compressed bytes: {path}")
    if failures:
        print("\nThe rebuild does not match the committed corpus:", file=sys.stderr)
        for line in failures:
            print(f"  {line}", file=sys.stderr)
        return 1
    print("Rebuild matches the committed corpus" + (" (byte for byte)." if not equivalent else "."))
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1:]))
