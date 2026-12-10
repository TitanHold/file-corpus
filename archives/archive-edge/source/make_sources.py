#!/usr/bin/env python3
"""
make_sources.py — Write the hand-specified archives of the archive-edge corpus to
source/spec.json.

spec.json is the single source every archive is written from, and it is also the ground
truth: which entries each archive is *meant* to hold (path, type, size, content, mode,
modification time, link target, device numbers) and, for compressed streams, what they
decompress to. A reader is checked against these intentions, not against what some other
tool made of the files.

Usage:  python3 source/make_sources.py   (rewrites source/spec.json)

Content is synthetic. File contents are given as small recipes ("text", "hex", "lorem",
"zeros", "range", "archive") so that spec.json stays readable; build_corpus.py expands them.
"""

from __future__ import annotations

import json
import os
from typing import Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))

T0 = 1767323046            # 2026-01-02T03:04:06Z: even seconds, so a zip DOS time holds it exactly
T_ODD = 1767323047         # one second later: a DOS time can only store even seconds
T_1975 = 173923200         # 1975-07-07T00:00:00Z: before the DOS epoch (1980)
T_1969 = -14182940         # 1969-07-20T20:17:40Z: negative Unix time
MIB = 1 << 20


# ---------------------------------------------------------------- content recipes

def text(s: str) -> Dict:
    return {"text": s}


def lorem(n: int, seed: int = 1, numbered: bool = False) -> Dict:
    """n bytes of deterministic pseudo-English (ASCII, LF line endings); numbered: every word
    carries a five-digit number, which makes the text far less repetitive."""
    return {"lorem": n, "seed": seed, **({"numbered": True} if numbered else {})}


def zeros(n: int) -> Dict:
    return {"zeros": n}


def byte_range(start: int, stop: int) -> Dict:
    return {"range": [start, stop]}


def archive(arc_id: str) -> Dict:
    """The bytes of another archive in this spec (nested archives)."""
    return {"archive": arc_id}


# ---------------------------------------------------------------- entry helpers
# Every entry has path, type, mode and mtime. Paths are POSIX style; a directory path ends in
# "/". Per-format extras (zip "method", "comment", tar "uname", ...) sit on the entry.

def F(path: str, content: Dict, mode: int = 0o644, mtime: int = T0, **kw) -> Dict:
    return {"path": path, "type": "file", "content": content, "mode": mode, "mtime": mtime, **kw}


def D(path: str, mode: int = 0o755, mtime: int = T0, **kw) -> Dict:
    assert path.endswith("/")
    return {"path": path, "type": "dir", "mode": mode, "mtime": mtime, **kw}


def SYM(path: str, target: str, mtime: int = T0, **kw) -> Dict:
    return {"path": path, "type": "symlink", "target": target, "mode": 0o777, "mtime": mtime, **kw}


def HARD(path: str, target: str, mode: int = 0o644, mtime: int = T0, **kw) -> Dict:
    return {"path": path, "type": "hardlink", "target": target, "mode": mode, "mtime": mtime, **kw}


def with_dirs(entries: List[Dict]) -> List[Dict]:
    """Insert an explicit entry for every parent directory, just before its first child."""
    out: List[Dict] = []
    seen = {e["path"] for e in entries if e["type"] == "dir"}
    for e in entries:
        parts = e["path"].rstrip("/").split("/")[:-1]
        for k in range(1, len(parts) + 1):
            d = "/".join(parts[:k]) + "/"
            if d not in seen:
                seen.add(d)
                out.append(D(d))
        out.append(e)
    return out


def named(path: str, **kw) -> Dict:
    """A small text file whose content names the file (handy for spotting a mix-up)."""
    return F(path, text(f"This file is called {path.rsplit('/', 1)[-1]!r}.\n"), **kw)


# ---------------------------------------------------------------- trees (shared payloads)

BASIC = with_dirs([
    F("hello.txt", text("Hello, archive!\n")),
    F("docs/readme.md", text("# archive-edge\n\nA small tree that every format holds.\n\n"
                             "- one file with CRLF line endings\n- one empty file\n- one empty directory\n")),
    F("docs/crlf.txt", text("line one\r\nline two\r\nno newline at the end")),
    F("data/all-bytes.bin", byte_range(0, 256)),
    F("data/lorem.txt", lorem(6000, seed=1)),
    F("empty.txt", text("")),
    D("empty-dir/"),
    F("deep/a/b/c/d/e/f/g/leaf.txt", text("Eight directories down.\n")),
    F("bin/run.sh", text("#!/bin/sh\necho ok\n"), mode=0o755),
    F("private.key", text("not a real key, just mode 0600\n"), mode=0o600),
])

UNICODE = with_dirs([
    F("café.txt", text("NFC: é is one code point (U+00E9).\n")),
    F("café.txt", text("NFD: e followed by U+0301 COMBINING ACUTE ACCENT.\n")),
    named("日本語/ファイル.txt"),
    named("Ελληνικά/αρχείο.txt"),
    named("Русский/файл.txt"),
    named("עברית.txt"),
    named("العربية.txt"),
    named("中文 空格.txt"),
    named("📦/🎁 gift.txt"),
    named("naïve résumé.txt"),
    D("Ünïcödé-ДИР/"),
])

# Names that are legal inside an archive but awkward or impossible on some file systems.
LONG_COMPONENT = "n" * 251 + ".txt"                       # 255 bytes, the usual NAME_MAX
LONG_DIRS = "/".join(f"{k:02d}-" + "d" * 47 for k in range(6))   # 6 x 50 = 300 characters
ODD_NAMES = with_dirs([
    named(" leading-space.txt"),
    named("trailing-space.txt "),
    named("trailing-dot."),
    named("colon:in:name.txt"),
    named("back\\slash.txt"),
    named("question?.txt"),
    named("star*.txt"),
    named('quote".txt'),
    named("pipe|lt<gt>.txt"),
    named("CON"),
    named("nul.txt"),
    named("Case.txt"),
    named("case.txt"),
    named("tab\tin-name.txt"),
    named("new\nline.txt"),
    named("-dash-first.txt"),
    named(".hidden"),
    named("..double-dot-prefix.txt"),
    named(LONG_COMPONENT),
    named(LONG_DIRS + "/deep.txt"),
])

CP437_NAMES = with_dirs([
    named("café.txt"),
    named("naïve.txt"),
    named("Größe.txt"),
    named("±½°.txt"),
    named("ÄÖÜ/über.txt"),
])

LINKS = with_dirs([
    F("target.txt", text("The real file.\n")),
    SYM("link-to-file", "target.txt"),
    D("real-dir/"),
    F("real-dir/inside.txt", text("Inside the real directory.\n")),
    SYM("link-to-dir", "real-dir"),
    SYM("dangling-link", "does/not/exist.txt"),
    SYM("sub/up-link", "../target.txt"),
    HARD("hardlink-to-target.txt", "target.txt"),
])

UNSAFE = [
    F("safe.txt", text("Extracting this one is fine.\n")),
    F("../escaped.txt", text("Written outside the extraction folder.\n"), unsafe="parent traversal"),
    F("sub/../../escaped-2.txt", text("Traversal hidden in the middle of the path.\n"),
      unsafe="parent traversal after a normal component"),
    F("/tmp/absolute.txt", text("Absolute path.\n"), unsafe="absolute path"),
    SYM("escape-link", "/etc", unsafe="symlink to an absolute directory"),
    F("escape-link/written-through-link.txt", text("Written through the symlink above.\n"),
      unsafe="path through a symlink that points outside"),
]

SPARSE_REAL = 16 * MIB
# (offset, content) chunks; everything else is a hole that reads as zero bytes.
# Chunk sizes are multiples of 512 except the last: GNU tar starts every chunk's data on a
# new 512-byte block, while Python's tarfile reads the chunks back to back. Archives written by
# GNU tar never tell the two apart, and neither do these.
SPARSE_CHUNKS = [
    [0, lorem(512, seed=19)],
    [1 * MIB, lorem(4096, seed=7)],
    [3 * MIB + 100, lorem(1024, seed=20)],
    [8 * MIB, lorem(512, seed=21)],
    [12 * MIB, lorem(1536, seed=8)],
    [15 * MIB, text("Chunk six: the old GNU header holds four, so two go to an extension block.\n")],
]


def sparse(path: str, real: int, chunks: List, mode: int = 0o644) -> Dict:
    return {"path": path, "type": "file", "mode": mode, "mtime": T0,
            "content": {"sparse": chunks, "size": real}}


# ---------------------------------------------------------------- archives

def A(arc_id: str, fmt: str, covers: List[str], entries: Optional[List[Dict]] = None,
      file: Optional[str] = None, **kw) -> Dict:
    """file: path under formats/, or None for an archive that only exists nested in another."""
    if file is None and not kw.get("nested_only"):
        ext = {"zip": ".zip", "tar": ".tar", "cpio": ".cpio", "7z": ".7z"}[fmt]
        file = f"{fmt}/{arc_id}{ext}"
    a = {"id": arc_id, "format": fmt, "file": file, "covers": covers}
    if entries is not None:
        a["entries"] = entries
    a.update(kw)
    return a


def methods(entries: List[Dict], **by_path) -> List[Dict]:
    """Copy entries, setting zip method per path ("store", "deflate", ...); files default to deflate."""
    out = []
    for e in entries:
        e = dict(e)
        if e["type"] == "file":
            e.setdefault("method", by_path.get(e["path"], "deflate"))
        out.append(e)
    return out


ZIP = [
    A("z01-basic", "zip", ["stored and deflated entries", "explicit directory entries",
                           "Unix modes 0755/0600 in external attributes", "CRLF content kept as is"],
      methods(BASIC, **{"hello.txt": "store", "data/all-bytes.bin": "store", "empty.txt": "store"})),
    A("z02-utf8-names", "zip", ["UTF-8 names with general purpose bit 11 (EFS) set",
                                "NFC and NFD spellings of the same name as two entries",
                                "CJK, Greek, Cyrillic, Hebrew, Arabic, 4-byte emoji"],
      methods(UNICODE), utf8_flag=True),
    A("z03-cp437-names", "zip", ["non-ASCII names in IBM code page 437, bit 11 clear",
                                 "the default a reader must assume when bit 11 is clear"],
      methods(CP437_NAMES), utf8_flag=False),
    A("z04-unicode-path-extra", "zip",
      ["Info-ZIP Unicode Path extra field (0x7075) holding the real UTF-8 name",
       "header name is a lossy cp437 fallback with '?' for what cp437 lacks",
       "a reader that ignores 0x7075 sees the fallback names"],
      methods(with_dirs([named("日本語.txt"), named("Ελληνικά.txt"), named("café ☕.txt")])),
      utf8_flag=False, unicode_path_extra=True),
    A("z05-empty-archive", "zip", ["no entries: only the 22-byte end of central directory record"], []),
    A("z06-empty-entries", "zip", ["zero-length stored file", "zero-length deflated file (a 2-byte deflate stream)",
                                   "directory entry with nothing in it",
                                   "file whose parent directory has no entry of its own"],
      [F("empty-stored.txt", text(""), method="store"),
       F("empty-deflated.txt", text(""), method="deflate"),
       D("only-a-dir/"),
       F("no-dir-entry/child.txt", text("My parent folder has no entry.\n"), method="deflate")]),
    A("z07-symlinks-and-attrs", "zip",
      ["Unix symlinks (S_IFLNK in the high 16 bits of external attributes, target as data)",
       "a dangling symlink and a symlink to a directory",
       "entries made on Windows (version made by = 0): read-only, hidden and archive DOS attributes",
       "a mode with setuid and sticky bits"],
      methods([F("target.txt", text("The real file.\n")),
               SYM("link-to-file", "target.txt"),
               D("real-dir/"),
               SYM("link-to-dir", "real-dir"),
               SYM("dangling-link", "does/not/exist.txt"),
               F("windows-readonly.txt", text("Made on Windows, read-only.\n"), host="windows", dos_attrs=0x21),
               F("windows-hidden.txt", text("Made on Windows, hidden.\n"), host="windows", dos_attrs=0x22),
               D("windows-dir/", host="windows", dos_attrs=0x10),
               F("setuid-sticky", text("#!/bin/sh\n"), mode=0o5755)])),
    A("z08-zip64-small", "zip",
      ["Zip64 extra fields (0x0001) in local and central headers of small entries",
       "0xFFFFFFFF placeholders in the 32-bit size and offset fields",
       "Zip64 end of central directory record and locator, 0xFFFF counts in the classic record",
       "what a streaming writer emits when it can't know sizes in advance"],
      methods(BASIC, **{"hello.txt": "store"}), zip64=True),
    A("z09-data-descriptors", "zip",
      ["general purpose bit 3: CRC and sizes are zero in the local header and follow the data",
       "data descriptor with its optional signature 0x08074b50",
       "data descriptor without the signature",
       "a stored entry with a data descriptor (a streaming reader can't find its end)"],
      [F("deflated-with-sig.txt", lorem(3000, seed=2), method="deflate", descriptor="signed"),
       F("deflated-no-sig.txt", lorem(2000, seed=3), method="deflate", descriptor="unsigned"),
       F("stored-with-sig.txt", text("Stored, sizes after the data.\n"), method="store", descriptor="signed")]),
    A("z10-comments-and-extras", "zip",
      ["archive comment (UTF-8, several lines)", "per-entry comments",
       "extended timestamp extra (0x5455) with a 1975 time that a DOS date can't hold",
       "odd second: the DOS time stores 2 s resolution, the 0x5455 field the exact second",
       "NTFS extra (0x000a) with 100 ns times", "an unknown extra field id that readers must skip"],
      [F("commented.txt", text("This entry has a comment.\n"), method="deflate",
         comment="Entry comment: ünïcödé is fine here too."),
       F("old-1975.txt", text("Modified in 1975.\n"), mtime=T_1975, method="store", extras=["ut"]),
       F("odd-second.txt", text("Modified at an odd second.\n"), mtime=T_ODD, method="store", extras=["ut"]),
       F("ntfs-times.txt", text("NTFS timestamps.\n"), method="store", extras=["ntfs"]),
       F("unknown-extra.txt", text("Carries extra field 0xCAFE.\n"), method="store", extras=["unknown"])],
      comment="archive-edge z10\nA comment over two lines, with ünïcödé.\n"),
    A("z11-nested", "zip",
      ["a zip inside a zip inside a zip (three levels)", "a tar and a tar.gz stored inside a zip",
       "inner archives stored, outer entry deflated"],
      [F("level-1.txt", text("Outermost.\n"), method="deflate"),
       F("inner.zip", archive("n-zip-level2"), method="store"),
       F("inner.tar", archive("n-tar-inner"), method="deflate"),
       F("inner.tar.gz", archive("n-tgz-inner"), method="store")]),
    A("z12-sfx-prefix", "zip",
      ["4 KiB of other bytes before the first local header (like a self-extracting stub)",
       "offsets in the central directory count from the start of the file (zip -A style)"],
      methods(with_dirs([F("payload.txt", text("Found after the stub.\n")), F("more/second.txt", lorem(800, seed=4))])),
      prefix={"lorem": 4096, "seed": 5}),
    A("z13-zipcrypto", "zip",
      ["traditional PKWARE encryption (ZipCrypto), password \"corpus\"",
       "one stored and one deflated encrypted entry, one unencrypted entry",
       "encryption header check byte from the CRC (bit 3 clear)"],
      [F("secret-stored.txt", text("Stored, then encrypted.\n"), method="store", encrypt=True),
       F("secret-deflated.txt", lorem(1200, seed=6), method="deflate", encrypt=True),
       F("plain.txt", text("Not encrypted.\n"), method="deflate")],
      password="corpus"),
    A("z14-duplicate-names", "zip",
      ["two entries with the same name and different content (the later one usually wins)",
       "a/b and a\\b: same path on Windows, different entries elsewhere",
       "a file entry and a directory entry with the same name"],
      [F("dup.txt", text("First copy.\n"), method="store"),
       F("dup.txt", text("Second copy, which most extractors keep.\n"), method="store"),
       F("a/b", text("Forward slash.\n"), method="store"),
       F("a\\b", text("Backslash.\n"), method="store"),
       F("same", text("A file called same.\n"), method="store"),
       D("same/")]),
    A("z15-unsafe-paths", "zip",
      ["\"zip slip\" fixtures for extractors: ../ traversal, an absolute path, a symlink out",
       "a file written through a symlink that points outside", "contents are harmless text"],
      [dict(e, method="store") if e["type"] == "file" else e for e in UNSAFE]),
    A("z16-bzip2-lzma-methods", "zip",
      ["compression method 12 (bzip2)", "method 14 (LZMA) with its 4-byte version/size prefix and EOS marker (bit 1)",
       "method 0 and 8 alongside"],
      [F("bzip2.txt", lorem(5000, seed=9), method="bzip2"),
       F("lzma.txt", lorem(5000, seed=10), method="lzma"),
       F("deflate.txt", lorem(5000, seed=11), method="deflate"),
       F("store.txt", text("Stored.\n"), method="store")]),
    A("z17-high-ratio", "zip",
      ["8 MiB of zero bytes deflated to 52 KiB (about 160:1 with fixed Huffman codes), for size and ratio limits",
       "a reader should check sizes before allocating; this one is honest about them"],
      [F("zeros.bin", zeros(8 * MIB), method="deflate"), F("note.txt", text("8 MiB of zeros next to me.\n"), method="store")]),
]

TAR = [
    A("t01-ustar-basic", "tar", ["POSIX ustar headers", "directories, regular files, an empty file, modes 0755/0600",
                                 "uname/gname set", "padded to a 10240-byte record"],
      BASIC, tar_format="ustar"),
    A("t02-v7", "tar", ["pre-POSIX (Version 7) headers: no magic, no owner names, no prefix",
                        "type flag NUL for files; directories marked only by a trailing /"],
      BASIC, tar_format="v7"),
    A("t03-ustar-prefix", "tar", ["ustar prefix field: paths up to 255 bytes split at a /",
                                  "a 100-byte name that fills the name field exactly (no NUL)"],
      with_dirs([named("p" * 60 + "/" + "q" * 70 + "/" + "r" * 90 + ".txt"),
                 named("x" * 96 + ".txt")]), tar_format="ustar"),
    A("t04-gnu-longnames", "tar", ["GNU ././@LongLink entries: type 'L' (long name) and 'K' (long link target)",
                                   "names with spaces, trailing dot or space, colon, backslash, tab, newline",
                                   "a 255-byte component and a 300-character directory path",
                                   "names Windows can't create (CON, nul.txt, ?, *, |, <, >, \")"],
      ODD_NAMES + [SYM("long-target-link", LONG_DIRS + "/deep.txt")], tar_format="gnu"),
    A("t05-pax-unicode", "tar", ["pax extended headers ('x'): UTF-8 path and linkpath",
                                 "fractional mtime, uid and gid above the octal limit, long uname",
                                 "a SCHILY.xattr record"],
      UNICODE + [SYM("链接", "café.txt"),
                 F("big-ids.txt", text("uid 3000000000, gid 4000000000.\n"), uid=3000000000, gid=4000000000,
                   uname="a-user-name-longer-than-thirty-two-bytes", mtime_frac="1767323046.123456789",
                   xattrs={"user.comment": "pax xattr"})],
      tar_format="pax"),
    A("t06-pax-global", "tar", ["pax global header ('g') that sets a comment and mtime for later entries",
                                "first.txt's own header mtime is 0: only the global header dates it",
                                "a per-file 'x' header that overrides the global one"],
      [F("first.txt", text("Takes the global mtime.\n")),
       F("second.txt", text("Overrides it.\n"), mtime=T_1975)], tar_format="pax",
      global_pax={"comment": "archive-edge global header", "mtime": str(T0)}),
    A("t07-links", "tar", ["symlink to a file, to a directory, dangling, relative with ..",
                           "hard link (type '1') to an earlier entry"],
      LINKS, tar_format="ustar"),
    A("t08-special-files", "tar", ["FIFO (type '6')", "character device 1,3 (type '3')",
                                   "block device 7,0 (type '4')", "contiguous file (type '7', read as a regular file)"],
      [{"path": "fifo", "type": "fifo", "mode": 0o644, "mtime": T0},
       {"path": "null-device", "type": "chardev", "mode": 0o666, "mtime": T0, "dev": [1, 3]},
       {"path": "loop-device", "type": "blockdev", "mode": 0o660, "mtime": T0, "dev": [7, 0]},
       F("contiguous.txt", text("Type 7 is read like type 0.\n"), contiguous=True)], tar_format="ustar"),
    A("t09-gnu-sparse", "tar", ["old GNU sparse format (type 'S') with six chunks: four in the header, two in an extension block",
                                "16 MiB real size, about 8 KiB stored", "a chunk that starts mid-block (offset 3 MiB + 100)", "holes read back as zero bytes"],
      [sparse("sparse-16mib.bin", SPARSE_REAL, SPARSE_CHUNKS)], tar_format="gnu"),
    A("t10-pax-sparse-1-0", "tar", ["GNU sparse 1.0 in pax headers (GNU.sparse.major/minor/name/realsize)",
                                    "sparse map at the start of the data", "file ending in a hole"],
      [sparse("sparse-ends-in-hole.bin", SPARSE_REAL, SPARSE_CHUNKS[:4])], tar_format="pax"),
    A("t11-base256-numbers", "tar", ["GNU base-256 numeric fields: negative mtime (1969) and a 3,000,000,000 uid",
                                     "readers that only parse octal fail here"],
      [F("moon-landing.txt", text("Modified 1969-07-20.\n"), mtime=T_1969),
       F("big-uid.txt", text("uid 3000000000.\n"), uid=3000000000)], tar_format="gnu"),
    A("t12-empty", "tar", ["an empty archive: only zero blocks, one 10240-byte record"], [], tar_format="ustar"),
    A("t13-no-end-marker", "tar", ["the two zero blocks that end an archive are missing",
                                   "the file just stops after the last entry's data"],
      [F("one.txt", text("First.\n")), F("two.txt", text("Last, then end of file.\n"))],
      tar_format="ustar", end_marker=False),
    A("t14-unsafe-paths", "tar", ["\"tar slip\" fixtures: ../ traversal, an absolute path, a symlink out and a file through it",
                                  "Python's tarfile 'data' filter rejects the ../ paths and the absolute symlink, "
                                  "strips the / from the absolute path, and lets the file through the link pass "
                                  "only because the link itself was refused"],
      UNSAFE, tar_format="pax"),
    A("t15-nested", "tar", ["a zip, a tar.gz and a plain tar inside a tar", "the inner tar holds another tar"],
      [F("inner.zip", archive("n-zip-level2")), F("inner.tar.gz", archive("n-tgz-inner")),
       F("inner.tar", archive("n-tar-outer"))], tar_format="ustar"),
    A("t16-raw-8bit-names", "tar", ["names stored as raw bytes with no pax header: one UTF-8, one Latin-1 (not valid UTF-8)",
                                    "a reader must not assume the bytes are UTF-8"],
      [F("utf8-café.txt", text("Name in UTF-8 bytes.\n")),
       # Stored under the bytes in path_bytes_hex ("caf\xe9.txt"); "path" is only a readable label.
       F("latin1-cafe.txt", text("Name in Latin-1 bytes: caf\\xe9.txt.\n"), path_bytes_hex="636166e92e747874")],
      tar_format="gnu"),
]

# Archives that only exist inside other archives.
NESTED = [
    A("n-zip-level3", "zip", ["innermost zip"], [F("level-3.txt", text("Three zips down.\n"), method="store")],
      nested_only=True),
    A("n-zip-level2", "zip", ["middle zip"], [F("level-2.txt", text("Two zips down.\n"), method="deflate"),
                                              F("innermost.zip", archive("n-zip-level3"), method="store")],
      nested_only=True),
    A("n-tar-inner", "tar", ["innermost tar"], [F("in-tar.txt", text("Inside a tar.\n"))], tar_format="ustar",
      nested_only=True),
    A("n-tar-outer", "tar", ["tar holding a tar"], [F("readme.txt", text("A tar in a tar.\n")),
                                                    F("deeper.tar", archive("n-tar-inner"))], tar_format="ustar",
      nested_only=True),
    A("n-tgz-inner", "gzip", ["tar.gz inside other archives"], file=None, nested_only=True,
      members=[{"content": archive("n-tar-inner")}]),
]

CPIO = [
    A("c01-newc", "cpio", ["SVR4 \"newc\" format (070701), 4-byte alignment",
                           "hard links: same inode, data stored once on the last link",
                           "symlinks, directories, an empty file", "TRAILER!!! and padding to 512 bytes"],
      BASIC + [F("links/target.txt", text("Linked three times.\n")),
               HARD("links/second-name.txt", "links/target.txt"),
               HARD("links/third-name.txt", "links/target.txt"),
               SYM("links/symlink", "target.txt")], cpio_format="newc"),
    A("c02-odc", "cpio", ["POSIX.1 portable \"odc\" format (070707), octal fields, no alignment",
                          "hard links: every link carries the data"],
      BASIC + [F("links/target.txt", text("Linked twice.\n")),
               HARD("links/second-name.txt", "links/target.txt"),
               SYM("links/symlink", "target.txt")], cpio_format="odc"),
    A("c03-newc-crc", "cpio", ["\"crc\" variant (070702): the check field is the byte sum of the data",
                               "UTF-8 names"],
      UNICODE, cpio_format="crc"),
]

SEVENZ = [
    A("s01-copy", "7z", ["Copy coder (method 00): data stored uncompressed",
                         "plain (not encoded) header", "empty files and an empty directory via kEmptyStream/kEmptyFile",
                         "mtimes (FILETIME) and attributes with the Unix-mode extension (0x8000)"],
      BASIC, coder="copy"),
    A("s02-lzma2-unicode", "7z", ["LZMA2 coder, solid: every file in one folder",
                                  "UTF-16LE names: NFC/NFD pair, CJK, RTL scripts, emoji (surrogate pairs)",
                                  "odd names: colon, backslash, trailing dot/space, tab, newline, 300-char path"],
      UNICODE + ODD_NAMES, coder="lzma2"),
    A("s03-encoded-header", "7z", ["header compressed with LZMA2 (kEncodedHeader), as 7-Zip writes by default",
                                   "the files are LZMA2 too"],
      BASIC, coder="lzma2", encode_header=True),
    A("s04-empty", "7z", ["no files: a 32-byte signature header with a zero-length next header"], [], coder="copy"),
]

# ---------------------------------------------------------------- compressed streams

COMPRESSED = [
    A("tar-gz", "gzip", ["t01 as .tar.gz (gzip, deflate)"], file="compressed/t01-ustar-basic.tar.gz",
      members=[{"content": archive("t01-ustar-basic"), "mtime": T0}], payload="t01-ustar-basic"),
    A("tar-bz2", "bzip2", ["t01 as .tar.bz2"], file="compressed/t01-ustar-basic.tar.bz2",
      streams=[archive("t01-ustar-basic")], payload="t01-ustar-basic"),
    A("tar-xz", "xz", ["t01 as .tar.xz (CRC64 check)"], file="compressed/t01-ustar-basic.tar.xz",
      streams=[{"content": archive("t01-ustar-basic"), "check": "crc64"}], payload="t01-ustar-basic"),
    A("tar-lzma", "lzma", ["t01 as .tar.lzma (LZMA \"alone\" format, unknown size, end marker)"],
      file="compressed/t01-ustar-basic.tar.lzma", content=archive("t01-ustar-basic"), payload="t01-ustar-basic"),
    A("tar-Z", "compress", ["t01 as .tar.Z (Unix compress, LZW, 16-bit, block mode)"],
      file="compressed/t01-ustar-basic.tar.Z", content=archive("t01-ustar-basic"), payload="t01-ustar-basic"),
    A("tar-zst", "zstd", ["t01 as .tar.zst: one frame of raw blocks (no entropy coding), content size and checksum"],
      file="compressed/t01-ustar-basic.tar.zst", payload="t01-ustar-basic",
      frames=[{"blocks": [{"raw": archive("t01-ustar-basic")}], "checksum": True, "content_size": True}]),
    A("g01-header-fields", "gzip", ["gzip FNAME in Latin-1, FCOMMENT, FEXTRA with two subfields, FHCRC",
                                    "OS byte 11 (NTFS), non-zero mtime"],
      file="compressed/g01-header-fields.txt.gz",
      members=[{"content": lorem(3000, seed=12), "name": "résumé.txt", "comment": "gzip comment, Latin-1: déjà vu",
                "extra": [["AE", "01020304"], ["XY", ""]], "hcrc": True, "mtime": T0, "os": 11}]),
    A("g02-multi-member", "gzip", ["three gzip members in one file; gunzip concatenates them",
                                   "a reader that stops after the first member loses data"],
      file="compressed/g02-multi-member.txt.gz",
      members=[{"content": text("Member one.\n"), "name": "one.txt"},
               {"content": text("Member two.\n"), "name": "two.txt"},
               {"content": lorem(2000, seed=13)}]),
    A("g03-empty", "gzip", ["gzip of zero bytes"], file="compressed/g03-empty.gz", members=[{"content": text("")}]),
    A("g04-stored-blocks", "gzip", ["deflate stored (uncompressed) blocks, including an empty one, then a fixed-Huffman block",
                                    "a 70,000-byte stored stretch that needs two stored blocks (limit 65,535)"],
      file="compressed/g04-stored-blocks.bin.gz",
      members=[{"content": lorem(71000, seed=18), "deflate": "stored-mix", "mtime": 0}]),
    A("g05-trailing-zeros", "gzip", ["a member followed by 512 zero bytes of padding (as on tapes); gzip ignores them"],
      file="compressed/g05-trailing-zeros.txt.gz",
      members=[{"content": text("Then zeros.\n")}], trailing_zeros=512),
    A("b01-multi-stream", "bzip2", ["two bzip2 streams back to back; bunzip2 concatenates them"],
      file="compressed/b01-multi-stream.txt.bz2", streams=[lorem(4000, seed=14), text("Second stream.\n")]),
    A("b02-empty", "bzip2", ["bzip2 of zero bytes (a stream with no blocks)"], file="compressed/b02-empty.bz2",
      streams=[text("")]),
    A("x01-sha256", "xz", ["xz with a SHA-256 integrity check"], file="compressed/x01-sha256.txt.xz",
      streams=[{"content": lorem(3000, seed=15), "check": "sha256"}]),
    A("x02-multi-stream-padding", "xz", ["two xz streams (CRC32, then no check) with 8 bytes of stream padding between them"],
      file="compressed/x02-multi-stream-padding.txt.xz",
      streams=[{"content": text("First xz stream.\n"), "check": "crc32"},
               {"content": text("Second xz stream, no check.\n"), "check": "none"}], padding=8),
    A("x03-empty", "xz", ["xz of zero bytes (a stream with no blocks)"], file="compressed/x03-empty.xz",
      streams=[{"content": text(""), "check": "crc64"}]),
    A("Z01-clear-code", "compress", ["12-bit maximum code width (compress -b12) in the header",
                                     "the 4,096-entry table fills several times, so CLEAR codes (256) restart it",
                                     "code width grows 9 to 12 bits, with compress's padding of each 8-code group "
                                     "whenever the width changes"],
      file="compressed/Z01-clear-code.txt.Z", content=lorem(60000, seed=16, numbered=True), maxbits=12),
    A("zs01-frames", "zstd", ["three frames: raw and RLE blocks with checksum; a skippable frame; a frame with "
                              "a window descriptor and no content size",
                              "an empty last block", "decoders must concatenate frames and skip the skippable one"],
      file="compressed/zs01-frames.txt.zst",
      frames=[{"blocks": [{"raw": text("Raw block, then ")}, {"rle": 0x2A, "size": 1000}, {"raw": text("\nend of frame one.\n")}],
               "checksum": True, "content_size": True},
              {"skippable": 0, "data": text("Skippable frame: decoders ignore these bytes.")},
              {"blocks": [{"raw": lorem(2000, seed=17)}, {"raw": text("")}], "checksum": False,
               "content_size": False}]),
]

ARCHIVES = ZIP + TAR + NESTED + CPIO + SEVENZ + COMPRESSED


def main() -> None:
    ids = [a["id"] for a in ARCHIVES]
    assert len(ids) == len(set(ids)), "duplicate archive id"
    spec = {"password": "corpus", "archives": ARCHIVES}
    with open(os.path.join(HERE, "spec.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(spec, f, indent=1, ensure_ascii=False)
        f.write("\n")
    files = [a for a in ARCHIVES if a.get("file")]
    print(f"Wrote {len(files)} archives (+{len(ARCHIVES) - len(files)} nested-only) to source/spec.json")


if __name__ == "__main__":
    main()
