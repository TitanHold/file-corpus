#!/usr/bin/env python3
"""compare_rebuild.py: after a corpus build script has run, check that the working tree
matches the commit it was built from.

Usage: python3 .github/scripts/compare_rebuild.py PATH [PATH ...]

Every file under PATH must be byte-identical to HEAD, with one allowance: a gzip or zip
file whose deflate stream differs is accepted when everything it holds is identical
(gzip header and uncompressed bytes for every concatenated member; zip entry order, names,
timestamps, attributes, CRCs and contents). Zip-based document formats (.docx, .xlsx, .odt,
.ods) count as zip. Different zlib builds (zlib, zlib-ng, Apple's) compress the same
input to different bytes, so the compressed stream alone is not a property of the
build script. For the same reason a .bz2, .xz or .lzma file (libbzip2, liblzma) is
accepted when it decompresses to the same bytes. New, deleted or otherwise changed
files fail.
"""
from __future__ import annotations

import bz2
import hashlib
import io
import lzma
import subprocess
import sys
import zipfile
import zlib

MAX_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
CHUNK_SIZE = 65536


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def gzip_header(data: bytes) -> bytes:
    """Bytes before the deflate stream of the leading RFC 1952 member (excluding XFL byte 8)."""
    if len(data) < 18:
        raise ValueError("truncated gzip member")
    if data[:3] != b"\x1f\x8b\x08":
        raise ValueError("not a gzip file")
    flags, pos = data[3], 10
    if flags & 0xE0:
        raise ValueError("reserved gzip flag bits set")
    if flags & 0x04:
        if pos + 2 > len(data):
            raise ValueError("truncated gzip FEXTRA length")
        xlen = int.from_bytes(data[pos:pos + 2], "little")
        pos += 2 + xlen
        if pos > len(data):
            raise ValueError("truncated gzip FEXTRA payload")
    for bit in (0x08, 0x10):
        if flags & bit:
            try:
                pos = data.index(b"\0", pos) + 1
            except ValueError as exc:
                raise ValueError("unterminated gzip header string") from exc
    if flags & 0x02:
        pos += 2
        if pos > len(data):
            raise ValueError("truncated gzip FHCRC")
    if pos + 8 > len(data):
        raise ValueError("truncated gzip member payload/trailer")
    # Byte 8 (XFL) only reports the compression level the encoder used; ignore it.
    return data[:8] + data[9:pos]


def _gzip_members_digest(data: bytes) -> tuple[list[bytes], str]:
    """Parse and hash every concatenated RFC 1952 gzip member within MAX_UNCOMPRESSED_BYTES."""
    headers: list[bytes] = []
    hasher = hashlib.sha256()
    total = 0
    remaining = data
    if not remaining:
        raise ValueError("empty gzip stream")
    while remaining:
        headers.append(gzip_header(remaining))
        dec = zlib.decompressobj(wbits=zlib.MAX_WBITS | 16)
        offset = 0
        while not dec.eof:
            if dec.unconsumed_tail:
                inp = dec.unconsumed_tail
            elif offset < len(remaining):
                inp = remaining[offset:offset + CHUNK_SIZE]
                offset += len(inp)
            else:
                raise ValueError("truncated gzip deflate stream")
            out = dec.decompress(inp, CHUNK_SIZE)
            total += len(out)
            if total > MAX_UNCOMPRESSED_BYTES:
                raise ValueError(f"decompressed gzip exceeded {MAX_UNCOMPRESSED_BYTES} byte limit")
            hasher.update(out)
        tail = dec.flush(CHUNK_SIZE)
        total += len(tail)
        if total > MAX_UNCOMPRESSED_BYTES:
            raise ValueError(f"decompressed gzip exceeded {MAX_UNCOMPRESSED_BYTES} byte limit")
        hasher.update(tail)
        remaining = dec.unused_data + remaining[offset:]
    return headers, hasher.hexdigest()


def same_gzip(old: bytes, new: bytes) -> bool:
    return _gzip_members_digest(old) == _gzip_members_digest(new)


def _stream_digest(data: bytes, dec) -> str:
    hasher = hashlib.sha256()
    total = 0
    offset = 0
    while offset < len(data):
        chunk = dec.decompress(data[offset:offset + CHUNK_SIZE], max_length=CHUNK_SIZE)
        total += len(chunk)
        if total > MAX_UNCOMPRESSED_BYTES:
            raise ValueError(f"decompressed stream exceeded {MAX_UNCOMPRESSED_BYTES} byte limit")
        hasher.update(chunk)
        offset += CHUNK_SIZE
        while getattr(dec, "needs_input", False) is False and not dec.eof:
            more = dec.decompress(b"", max_length=CHUNK_SIZE)
            if not more:
                break
            total += len(more)
            if total > MAX_UNCOMPRESSED_BYTES:
                raise ValueError(f"decompressed stream exceeded {MAX_UNCOMPRESSED_BYTES} byte limit")
            hasher.update(more)
    if not dec.eof:
        raise EOFError("truncated compressed stream")
    return hasher.hexdigest()


def same_stream(path: str, old: bytes, new: bytes) -> bool:
    if path.endswith(".bz2"):
        return _stream_digest(old, bz2.BZ2Decompressor()) == _stream_digest(new, bz2.BZ2Decompressor())
    fmt = lzma.FORMAT_ALONE if path.endswith(".lzma") else lzma.FORMAT_XZ
    return _stream_digest(old, lzma.LZMADecompressor(format=fmt)) == _stream_digest(new, lzma.LZMADecompressor(format=fmt))


GZIP_EXTENSIONS = (".gz", ".tgz", ".svgz", ".mgz")
STREAM_EXTENSIONS = (".bz2", ".xz", ".lzma")
ZIP_EXTENSIONS = (".zip", ".docx", ".xlsx", ".odt", ".ods")
ZIP_FIELDS = ("filename", "date_time", "compress_type", "comment", "extra", "create_system",
              "create_version", "extract_version", "flag_bits", "internal_attr",
              "external_attr", "CRC", "file_size")


def _zip_entry_digest(zf: zipfile.ZipFile, info: zipfile.ZipInfo, budget: list[int]) -> str:
    hasher = hashlib.sha256()
    with zf.open(info, "r") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            budget[0] += len(chunk)
            if budget[0] > MAX_UNCOMPRESSED_BYTES:
                raise ValueError(f"decompressed zip exceeded {MAX_UNCOMPRESSED_BYTES} byte limit")
            hasher.update(chunk)
    return hasher.hexdigest()


def same_zip(old: bytes, new: bytes) -> bool:
    budget_a, budget_b = [0], [0]
    with zipfile.ZipFile(io.BytesIO(old)) as a, zipfile.ZipFile(io.BytesIO(new)) as b:
        if a.comment != b.comment or len(a.infolist()) != len(b.infolist()):
            return False
        for x, y in zip(a.infolist(), b.infolist()):
            if any(getattr(x, f) != getattr(y, f) for f in ZIP_FIELDS):
                return False
            if _zip_entry_digest(a, x, budget_a) != _zip_entry_digest(b, y, budget_b):
                return False
    return True


def parse_porcelain_z(status: bytes) -> list[tuple[str, str]]:
    """Parse `git status --porcelain=v1 -z` handling two-token rename/copy entries."""
    tokens = status.decode("utf-8", "surrogateescape").split("\0")
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        if not entry:
            i += 1
            continue
        code, path = entry[:2], entry[3:]
        out.append((code, path))
        if code[0] in ("R", "C") or code[1] in ("R", "C"):
            i += 2
        else:
            i += 1
    return out


def main(paths: list[str]) -> int:
    status = git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *paths)
    failures, equivalent = [], []
    for code, path in parse_porcelain_z(status):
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
        except (ValueError, OSError, EOFError, zipfile.BadZipFile, lzma.LZMAError, zlib.error, RuntimeError, NotImplementedError) as e:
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
