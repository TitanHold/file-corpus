#!/usr/bin/env python3
"""
build_corpus.py — Build the archive-edge corpus from source/spec.json, using only the Python
standard library (3.12 or later).

Every container is written byte by byte from its published specification by the code in this
file: ZIP (PKWARE APPNOTE 6.3.10), tar (POSIX ustar/pax, GNU, V7), cpio (newc/crc/odc), 7z
(7zFormat.txt), gzip (RFC 1952) with a deflate encoder of its own (RFC 1951, fixed Huffman
codes with LZ77 matches), Unix compress (LZW, .Z) and Zstandard frames with raw and RLE blocks
(RFC 8878). zipfile, tarfile and gzip are not used to write anything, so the verifier can use
them as independent readers. bzip2, xz and LZMA payloads come from the bz2 and lzma modules
(libbzip2 and liblzma), as no honest alternative exists in the standard library.

Usage:  python3 build_corpus.py      (rebuilds formats/ and manifest.json)

Deterministic: fixed times, owners, entry order and encryption salt. Everything except the
bzip2/xz/LZMA streams is byte-identical on every platform, because no zlib build is involved.
"""

from __future__ import annotations

import bz2
import datetime as dt
import hashlib
import json
import lzma
import os
import shutil
import struct
import zlib
from typing import Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.join(ROOT, "source")
OUT = os.path.join(ROOT, "formats")
SPEC = json.load(open(os.path.join(SOURCE, "spec.json"), encoding="utf-8"))
BY_ID = {a["id"]: a for a in SPEC["archives"]}
UID = GID = 1000
OWNER = "corpus"

# ================================================================ content recipes

WORDS = ("lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor incididunt ut "
         "labore et dolore magna aliqua archive corpus deflate entry header record block stream folder "
         "member trailer sparse hole inode symlink extract verify manifest window literal match "
         "distance length checksum quartz zephyr jungle vortex kayak").split()


def lorem_bytes(n: int, seed: int, numbered: bool = False) -> bytes:
    """Deterministic pseudo-English: words from WORDS picked by a 64-bit LCG, some with a
    number attached (every one, with a five-digit number, if numbered), lines of about 70
    characters."""
    x = seed & 0xFFFFFFFFFFFFFFFF or 1
    out = bytearray()
    line = 0
    while len(out) < n:
        x = (x * 6364136223846793005 + 1442695040888963407) & 0xFFFFFFFFFFFFFFFF
        w = WORDS[(x >> 33) % len(WORDS)]
        if numbered:
            w += "%05d" % ((x >> 13) % 100000)
        elif (x >> 20) % 7 == 0:
            w += str((x >> 40) % 1000)
        if line + len(w) > 70:
            out += b"\n"
            line = 0
        elif line:
            out += b" "
            line += 1
        out += w.encode()
        line += len(w)
    return bytes(out[:n])


_ARCHIVE_CACHE: Dict[str, bytes] = {}


def expand(c: Dict) -> bytes:
    if "text" in c:
        return c["text"].encode("utf-8")
    if "lorem" in c:
        return lorem_bytes(c["lorem"], c["seed"], c.get("numbered", False))
    if "zeros" in c:
        return bytes(c["zeros"])
    if "range" in c:
        return bytes(range(*c["range"]))
    if "hex" in c:
        return bytes.fromhex(c["hex"])
    if "archive" in c:
        return build_bytes(BY_ID[c["archive"]])
    if "sparse" in c:
        buf = bytearray(c["size"])
        for off, chunk in c["sparse"]:
            data = expand(chunk)
            buf[off:off + len(data)] = data
        return bytes(buf)
    raise ValueError(f"unknown content recipe {c}")


def sparse_chunks(c: Dict) -> List[Tuple[int, bytes]]:
    return [(off, expand(chunk)) for off, chunk in c["sparse"]]


def entry_data(e: Dict) -> bytes:
    if e["type"] == "file":
        return expand(e["content"])
    if e["type"] == "symlink":
        return e["target"].encode("utf-8")
    return b""


def path_bytes(e: Dict) -> bytes:
    return bytes.fromhex(e["path_bytes_hex"]) if "path_bytes_hex" in e else e["path"].encode("utf-8")


# ================================================================ deflate (RFC 1951)

LEN_BASE = [3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115,
            131, 163, 195, 227, 258]
LEN_EXTRA = [0] * 8 + [1] * 4 + [2] * 4 + [3] * 4 + [4] * 4 + [5] * 4 + [0]
DIST_BASE = [1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537,
             2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577]
DIST_EXTRA = [0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13]


def _rev(code: int, n: int) -> int:
    r = 0
    for _ in range(n):
        r = (r << 1) | (code & 1)
        code >>= 1
    return r


def _fixed_litlen(sym: int) -> Tuple[int, int]:
    if sym < 144:
        return _rev(0x30 + sym, 8), 8
    if sym < 256:
        return _rev(0x190 + sym - 144, 9), 9
    if sym < 280:
        return _rev(sym - 256, 7), 7
    return _rev(0xC0 + sym - 280, 8), 8


FIXED_LL = [_fixed_litlen(s) for s in range(288)]
FIXED_D = [(_rev(d, 5), 5) for d in range(30)]
LEN_SYM = [0] * 259
for _i, _b in enumerate(LEN_BASE):
    for _l in range(_b, (LEN_BASE[_i + 1] if _i + 1 < len(LEN_BASE) else 259)):
        LEN_SYM[_l] = _i
LEN_SYM[258] = 28


class BitWriter:
    """LSB-first bit packing, as deflate requires."""

    def __init__(self) -> None:
        self.out = bytearray()
        self.acc = 0
        self.n = 0

    def bits(self, value: int, n: int) -> None:
        self.acc |= value << self.n
        self.n += n
        while self.n >= 8:
            self.out.append(self.acc & 0xFF)
            self.acc >>= 8
            self.n -= 8

    def align(self) -> None:
        if self.n:
            self.bits(0, 8 - self.n)

    def done(self) -> bytes:
        self.align()
        return bytes(self.out)


def _match_len(data: bytes, j: int, i: int, maxl: int) -> int:
    if data[j:j + maxl] == data[i:i + maxl]:
        return maxl
    lo, hi = 0, maxl  # data[j:j+lo] == data[i:i+lo], data[j:j+hi] != data[i:i+hi]
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if data[j:j + mid] == data[i:i + mid]:
            lo = mid
        else:
            hi = mid
    return lo


def lz77(data: bytes):
    """Greedy LZ77 over a 32 KiB window with 3-byte hash chains. Yields ("lit", byte) and
    ("match", length, distance)."""
    n, i = len(data), 0
    head: Dict[bytes, List[int]] = {}

    def insert(p: int) -> None:
        if p + 3 <= n:
            lst = head.setdefault(data[p:p + 3], [])
            lst.append(p)
            if len(lst) > 16:
                del lst[0]

    while i < n:
        best, dist = 0, 0
        if i + 3 <= n:
            maxl = min(258, n - i)
            for j in reversed(head.get(data[i:i + 3], ())):
                if i - j > 32768:
                    break
                if best and data[j + best:j + best + 1] != data[i + best:i + best + 1]:
                    continue
                ln = _match_len(data, j, i, maxl)
                if ln > best:
                    best, dist = ln, i - j
                    if ln == maxl:
                        break
        if best >= 3:
            yield ("match", best, dist)
            for p in (range(i, i + best) if best <= 32 else (i, i + 1, i + best - 2, i + best - 1)):
                insert(p)
            i += best
        else:
            yield ("lit", data[i])
            insert(i)
            i += 1


def _fixed_block(w: BitWriter, data: bytes, final: bool) -> None:
    w.bits(1 if final else 0, 1)
    w.bits(1, 2)  # BTYPE 01: fixed Huffman codes
    for tok in lz77(data):
        if tok[0] == "lit":
            w.bits(*FIXED_LL[tok[1]])
        else:
            _, ln, d = tok
            s = LEN_SYM[ln]
            w.bits(*FIXED_LL[257 + s])
            if LEN_EXTRA[s]:
                w.bits(ln - LEN_BASE[s], LEN_EXTRA[s])
            ds = max(k for k in range(30) if DIST_BASE[k] <= d)
            w.bits(*FIXED_D[ds])
            if DIST_EXTRA[ds]:
                w.bits(d - DIST_BASE[ds], DIST_EXTRA[ds])
    w.bits(*FIXED_LL[256])


def _stored_block(w: BitWriter, data: bytes, final: bool) -> None:
    w.bits(1 if final else 0, 1)
    w.bits(0, 2)
    w.align()
    w.bits(len(data), 16)
    w.bits(len(data) ^ 0xFFFF, 16)
    w.out += data


def deflate(data: bytes, mode: str = "fixed") -> bytes:
    """Raw deflate stream. "fixed": one fixed-Huffman block. "stored-mix": an empty stored
    block, stored blocks for the first 70,000 bytes, then a fixed-Huffman final block."""
    w = BitWriter()
    if mode == "fixed":
        _fixed_block(w, data, True)
    elif mode == "stored-mix":
        _stored_block(w, b"", False)
        _stored_block(w, data[:65535], False)
        _stored_block(w, data[65535:70000], False)
        _fixed_block(w, data[70000:], True)
    else:
        raise ValueError(mode)
    return w.done()


# ================================================================ gzip (RFC 1952)

def gzip_member(m: Dict) -> bytes:
    data = expand(m["content"])
    flg = 0
    tail = b""
    if m.get("extra") is not None:
        flg |= 0x04
        sub = b"".join(k.encode("ascii") + struct.pack("<H", len(bytes.fromhex(v))) + bytes.fromhex(v)
                       for k, v in m["extra"])
        tail += struct.pack("<H", len(sub)) + sub
    if m.get("name") is not None:
        flg |= 0x08
        tail += m["name"].encode("latin-1") + b"\0"
    if m.get("comment") is not None:
        flg |= 0x10
        tail += m["comment"].encode("latin-1") + b"\0"
    head = b"\x1f\x8b\x08" + bytes([flg | (0x02 if m.get("hcrc") else 0)]) + \
        struct.pack("<I", m.get("mtime", 0)) + b"\x00" + bytes([m.get("os", 3)]) + tail
    if m.get("hcrc"):
        head += struct.pack("<H", zlib.crc32(head) & 0xFFFF)
    return head + deflate(data, m.get("deflate", "fixed")) + struct.pack("<II", zlib.crc32(data), len(data) & 0xFFFFFFFF)


def build_gzip(a: Dict) -> bytes:
    return b"".join(gzip_member(m) for m in a["members"]) + bytes(a.get("trailing_zeros", 0))


# ================================================================ ZIP (APPNOTE 6.3.10)

METHODS = {"store": 0, "deflate": 8, "bzip2": 12, "lzma": 14}
S_IFDIR, S_IFREG, S_IFLNK = 0o040000, 0o100000, 0o120000
LZMA_PROPS = {"id": lzma.FILTER_LZMA1, "dict_size": 1 << 16, "lc": 3, "lp": 0, "pb": 2}


def dos_datetime(t: int) -> Tuple[int, int, Tuple[int, ...]]:
    d = dt.datetime.fromtimestamp(t, dt.timezone.utc)
    if d.year < 1980:
        d = dt.datetime(1980, 1, 1)
    tup = (d.year, d.month, d.day, d.hour, d.minute, d.second - d.second % 2)
    return ((tup[3] << 11) | (tup[4] << 5) | (tup[5] // 2),
            ((tup[0] - 1980) << 9) | (tup[1] << 5) | tup[2], tup)


def filetime(t: int) -> int:
    return (t + 11644473600) * 10_000_000


def zip_compress(method: str, data: bytes) -> bytes:
    if method == "store":
        return data
    if method == "deflate":
        return deflate(data)
    if method == "bzip2":
        return bz2.compress(data, 9)
    if method == "lzma":
        props = bytes([(LZMA_PROPS["pb"] * 5 + LZMA_PROPS["lp"]) * 9 + LZMA_PROPS["lc"]]) + \
            struct.pack("<I", LZMA_PROPS["dict_size"])
        return b"\x09\x14" + struct.pack("<H", len(props)) + props + \
            lzma.compress(data, format=lzma.FORMAT_RAW, filters=[LZMA_PROPS])
    raise ValueError(method)


class ZipCrypto:
    """Traditional PKWARE encryption (APPNOTE 6.1)."""
    TABLE = []
    for _n in range(256):
        _c = _n
        for _ in range(8):
            _c = (_c >> 1) ^ 0xEDB88320 if _c & 1 else _c >> 1
        TABLE.append(_c)

    def __init__(self, password: bytes):
        self.k = [0x12345678, 0x23456789, 0x34567890]
        for b in password:
            self.update(b)

    def crc(self, c: int, b: int) -> int:
        return (c >> 8) ^ self.TABLE[(c ^ b) & 0xFF]

    def update(self, b: int) -> None:
        k = self.k
        k[0] = self.crc(k[0], b)
        k[1] = ((k[1] + (k[0] & 0xFF)) * 134775813 + 1) & 0xFFFFFFFF
        k[2] = self.crc(k[2], k[1] >> 24)

    def encrypt(self, data: bytes) -> bytes:
        out = bytearray()
        for p in data:
            t = (self.k[2] | 2) & 0xFFFF
            out.append(p ^ (((t * (t ^ 1)) >> 8) & 0xFF))
            self.update(p)
        return bytes(out)


def zip_name(e: Dict, a: Dict) -> Tuple[bytes, int, bytes]:
    """Header name bytes, the EFS flag, and the 0x7075 extra field (or b"")."""
    name = e["path"]
    comment = e.get("comment", "")
    if a.get("utf8_flag") is False:
        if a.get("unicode_path_extra"):
            raw = name.encode("cp437", "replace")
            upath = b"\x01" + struct.pack("<I", zlib.crc32(raw)) + name.encode("utf-8")
            return raw, 0, struct.pack("<HH", 0x7075, len(upath)) + upath
        return name.encode("cp437"), 0, b""
    if a.get("utf8_flag") or not (name + comment).isascii():
        return name.encode("utf-8"), 0x800, b""
    return name.encode("ascii"), 0, b""


def build_zip(a: Dict) -> bytes:
    out = bytearray(expand(a["prefix"]) if a.get("prefix") else b"")
    central = []
    z64 = bool(a.get("zip64"))
    for e in a["entries"]:
        typ = e["type"]
        data = entry_data(e)
        method = "store" if typ != "file" else e.get("method", "deflate")
        comp = zip_compress(method, data)
        crc = zlib.crc32(data)
        name, flags, upath = zip_name(e, a)
        if method == "lzma":
            flags |= 0x02  # EOS marker present
        if e.get("descriptor"):
            flags |= 0x08
        if e.get("encrypt"):
            flags |= 0x01
            salt = hashlib.sha256(b"archive-edge salt " + name).digest()[:11]
            comp = ZipCrypto(a["password"].encode()).encrypt(salt + bytes([crc >> 24]) + comp)
        dtime, ddate, _ = dos_datetime(e["mtime"])
        windows = e.get("host") == "windows"
        if windows:
            made_by, ext_attr = 0x003F, e["dos_attrs"]
        else:
            made_by = 0x033F
            kind = {"file": S_IFREG, "dir": S_IFDIR, "symlink": S_IFLNK}[typ]
            ext_attr = ((kind | e["mode"]) << 16) | (0x10 if typ == "dir" else 0)
        need = {"store": 10, "deflate": 20, "bzip2": 46, "lzma": 63}[method]
        if typ == "dir" or e.get("encrypt"):
            need = max(need, 20)
        if z64:
            need = max(need, 45)

        lextra = cextra = upath
        for x in e.get("extras", []):
            if x == "ut":
                f = struct.pack("<HHBi", 0x5455, 5, 1, e["mtime"])
                lextra += f
                cextra += f
            elif x == "ntfs":
                ft = filetime(e["mtime"])
                f = struct.pack("<HHIHHQQQ", 0x000A, 32, 0, 1, 24, ft, ft, ft)
                lextra += f
                cextra += f
            elif x == "unknown":
                f = struct.pack("<HH", 0xCAFE, 4) + b"\xde\xad\xbe\xef"
                lextra += f
                cextra += f
        offset = len(out)
        if z64:
            lextra = struct.pack("<HHQQ", 0x0001, 16, len(data), len(comp)) + lextra
            cextra = struct.pack("<HHQQQ", 0x0001, 24, len(data), len(comp), offset) + cextra
            l_crc, l_csize, l_usize = crc, 0xFFFFFFFF, 0xFFFFFFFF
            c_csize = c_usize = c_off = 0xFFFFFFFF
        else:
            l_crc, l_csize, l_usize = crc, len(comp), len(data)
            c_csize, c_usize, c_off = len(comp), len(data), offset
        if e.get("descriptor"):
            l_crc = l_csize = l_usize = 0
        mcode = METHODS[method]
        out += struct.pack("<IHHHHHIIIHH", 0x04034B50, need, flags, mcode, dtime, ddate,
                           l_crc, l_csize, l_usize, len(name), len(lextra)) + name + lextra + comp
        if e.get("descriptor"):
            if e["descriptor"] == "signed":
                out += struct.pack("<I", 0x08074B50)
            out += struct.pack("<III", crc, len(comp), len(data))
        ecomment = e.get("comment", "").encode("utf-8" if flags & 0x800 else "cp437")
        central.append(struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, made_by, need, flags, mcode, dtime, ddate,
                                   crc, c_csize, c_usize, len(name), len(cextra), len(ecomment), 0,
                                   0, ext_attr, c_off) + name + cextra + ecomment)
    cd_off = len(out)
    cd = b"".join(central)
    out += cd
    comment = a.get("comment", "").encode("utf-8")
    n = len(central)
    if z64:
        eocd64_off = len(out)
        out += struct.pack("<IQHHIIQQQQ", 0x06064B50, 44, 0x033F, 45, 0, 0, n, n, len(cd), cd_off)
        out += struct.pack("<IIQI", 0x07064B50, 0, eocd64_off, 1)
        out += struct.pack("<IHHHHIIH", 0x06054B50, 0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF,
                           0xFFFFFFFF, 0xFFFFFFFF, len(comment)) + comment
    else:
        out += struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, n, n, len(cd), cd_off, len(comment)) + comment
    return bytes(out)


# ================================================================ tar (POSIX.1-2001 ustar/pax, GNU, V7)

BLOCK, RECORD = 512, 10240
TYPEFLAG = {"file": b"0", "hardlink": b"1", "symlink": b"2", "chardev": b"3", "blockdev": b"4",
            "dir": b"5", "fifo": b"6"}


def tar_num(value: int, width: int, fmt: str) -> bytes:
    """Octal, NUL-terminated; GNU base-256 (top bit set, big-endian) when octal can't hold it."""
    if 0 <= value < 8 ** (width - 1):
        return b"%0*o" % (width - 1, value) + b"\0"
    if fmt != "gnu" or value < 0:
        raise ValueError(f"{value} does not fit a {width}-byte octal field")
    return b"\x80" + value.to_bytes(width - 1, "big")


def tar_base256_negative(value: int, width: int) -> bytes:
    return (value % (1 << (8 * width))).to_bytes(width, "big")


def tar_field_num(value: int, width: int, fmt: str) -> bytes:
    if value < 0:
        if fmt != "gnu":
            raise ValueError("negative value needs GNU base-256")
        return tar_base256_negative(value, width)
    return tar_num(value, width, fmt)


def tar_header(name: bytes, *, mode: int, uid: int, gid: int, size: int, mtime: int, typeflag: bytes,
               linkname: bytes = b"", fmt: str, uname: str = "", gname: str = "", dev=(0, 0),
               prefix: bytes = b"", gnu_sparse: Optional[Tuple[List[Tuple[int, int]], bool, int]] = None) -> bytes:
    assert len(name) <= 100 and len(linkname) <= 100 and len(prefix) <= 155, name
    h = bytearray(BLOCK)
    h[0:len(name)] = name
    h[100:108] = tar_field_num(mode, 8, fmt)
    h[108:116] = tar_field_num(uid, 8, fmt)
    h[116:124] = tar_field_num(gid, 8, fmt)
    h[124:136] = tar_field_num(size, 12, fmt)
    h[136:148] = tar_field_num(mtime, 12, fmt)
    h[148:156] = b" " * 8
    h[156:157] = typeflag
    h[157:157 + len(linkname)] = linkname
    if fmt != "v7":
        h[257:265] = b"ustar  \0" if fmt == "gnu" else b"ustar\x0000"
        u, g = uname.encode("utf-8")[:32], gname.encode("utf-8")[:32]
        h[265:265 + len(u)] = u
        h[297:297 + len(g)] = g
        if typeflag in (b"3", b"4"):
            h[329:337] = tar_num(dev[0], 8, fmt)
            h[337:345] = tar_num(dev[1], 8, fmt)
        if fmt == "gnu":
            assert not prefix
            if gnu_sparse:
                chunks, extended, real = gnu_sparse
                for k, (off, ln) in enumerate(chunks):
                    h[386 + 24 * k:398 + 24 * k] = tar_num(off, 12, fmt)
                    h[398 + 24 * k:410 + 24 * k] = tar_num(ln, 12, fmt)
                h[482] = 1 if extended else 0
                h[483:495] = tar_num(real, 12, fmt)
        else:
            h[345:345 + len(prefix)] = prefix
    h[148:156] = b"%06o\0 " % sum(h)
    return bytes(h)


def pad(data: bytes, unit: int = BLOCK) -> bytes:
    return data + bytes(-len(data) % unit)


def pax_records(recs: List[Tuple[str, bytes]]) -> bytes:
    out = b""
    for key, value in recs:
        body = b" " + key.encode("utf-8") + b"=" + value + b"\n"
        n = len(body) + 1
        while len(str(n)) + len(body) != n:
            n = len(str(n)) + len(body)
        out += str(n).encode() + body
    return out


def ascii_fallback(b: bytes, limit: int = 100) -> bytes:
    return bytes(c if 32 <= c < 127 else 0x5F for c in b)[:limit]


def split_ustar(name: bytes) -> Optional[Tuple[bytes, bytes]]:
    """(prefix, name) for the ustar fields, or None if it can't be split."""
    if len(name) <= 100:
        return b"", name
    for k in range(len(name) - 1, 0, -1):
        if name[k:k + 1] == b"/" and k <= 155 and len(name) - k - 1 <= 100 and len(name) - k - 1 > 0:
            return name[:k], name[k + 1:]
    return None


def build_tar(a: Dict) -> bytes:
    fmt = a["tar_format"]
    out = bytearray()
    if a.get("global_pax"):
        recs = pax_records([(k, v.encode("utf-8")) for k, v in a["global_pax"].items()])
        out += tar_header(b"GlobalHead.0", mode=0o644, uid=0, gid=0, size=len(recs), mtime=0,
                          typeflag=b"g", fmt="ustar") + pad(recs)
    for e in a["entries"]:
        typ = e["type"]
        name = path_bytes(e)
        link = e.get("target", "").encode("utf-8")
        data = entry_data(e) if typ == "file" else b""
        uid, gid = e.get("uid", UID), e.get("gid", GID)
        uname, gname = (e.get("uname", OWNER), e.get("gname", OWNER)) if fmt != "v7" else ("", "")
        typeflag = TYPEFLAG[typ]
        if e.get("contiguous"):
            typeflag = b"7"
        if fmt == "v7" and typ in ("file", "dir"):
            typeflag = b"\0"
        mtime = e["mtime"]
        sparse = e.get("content", {}).get("sparse") is not None
        pax: List[Tuple[str, bytes]] = []
        prefix = b""
        hname, hlink = name, link
        gnu_sparse = None

        if sparse:
            chunks = sparse_chunks(e["content"])
            real = e["content"]["size"]
            mp = [(off, len(d)) for off, d in chunks]
            if mp[-1][0] + mp[-1][1] < real:
                mp.append((real, 0))  # GNU convention: a final empty chunk marks a trailing hole
            data = b"".join(d for _, d in chunks)
            if fmt == "gnu":
                typeflag = b"S"
                head, rest = mp[:4], mp[4:]
                gnu_sparse = (head, bool(rest), real)
            else:  # pax, GNU sparse 1.0
                pax += [("GNU.sparse.major", b"1"), ("GNU.sparse.minor", b"0"),
                        ("GNU.sparse.name", name), ("GNU.sparse.realsize", str(real).encode())]
                hname = b"GNUSparseFile.0/" + name
                smap = str(len(mp)).encode() + b"\n" + b"".join(b"%d\n%d\n" % (o, ln) for o, ln in mp)
                data = pad(smap) + data

        size = len(data)
        if fmt == "pax":
            if not name.isascii() or split_ustar(hname) is None:
                pax.append(("path", name))
                hname = ascii_fallback(name)
            if not link.isascii() or len(link) > 100:
                pax.append(("linkpath", link))
                hlink = ascii_fallback(link)
            for key, val in (("uid", uid), ("gid", gid)):
                if val >= 8 ** 7:
                    pax.append((key, str(val).encode()))
            if uid >= 8 ** 7:
                uid = 0
            if gid >= 8 ** 7:
                gid = 0
            if not uname.isascii() or len(uname) > 32:
                pax.append(("uname", uname.encode("utf-8")))
            if "mtime_frac" in e:
                pax.append(("mtime", e["mtime_frac"].encode()))
            elif "mtime" in a.get("global_pax", {}) and str(mtime) != a["global_pax"]["mtime"]:
                pax.append(("mtime", str(mtime).encode()))  # override the global header
            for k, v in sorted(e.get("xattrs", {}).items()):
                pax.append(("SCHILY.xattr." + k, v.encode("utf-8")))
            if pax:
                recs = pax_records(pax)
                pname = ascii_fallback(b"PaxHeaders/" + name.rstrip(b"/").rsplit(b"/", 1)[-1])
                out += tar_header(pname, mode=0o644, uid=0, gid=0, size=len(recs), mtime=mtime,
                                  typeflag=b"x", fmt="ustar") + pad(recs)
        if fmt == "gnu":
            for flag, val in ((b"K", link), (b"L", name)):
                if len(val) > 100:
                    out += tar_header(b"././@LongLink", mode=0o644, uid=0, gid=0, size=len(val) + 1, mtime=0,
                                      typeflag=flag, fmt="gnu", uname="root", gname="root") + pad(val + b"\0")
            hname, hlink = name[:100], link[:100]
        if fmt in ("ustar", "v7", "pax"):
            sp = split_ustar(hname)
            if sp is None or (fmt == "v7" and sp[0]):
                raise ValueError(f"{a['id']}: name too long for {fmt}: {hname!r}")
            prefix, hname = sp
        if fmt == "pax" and str(mtime) == a.get("global_pax", {}).get("mtime"):
            mtime = 0  # left to the global header: a reader that ignores it sees 1970-01-01
        out += tar_header(hname, mode=e["mode"], uid=uid, gid=gid, size=size, mtime=mtime, typeflag=typeflag,
                          linkname=hlink, fmt=fmt, uname=uname, gname=gname, dev=tuple(e.get("dev", (0, 0))),
                          prefix=prefix, gnu_sparse=gnu_sparse)
        if gnu_sparse and gnu_sparse[1]:
            rest = mp[4:]
            for k in range(0, len(rest), 21):
                blk = bytearray(BLOCK)
                for j, (off, ln) in enumerate(rest[k:k + 21]):
                    blk[24 * j:24 * j + 12] = tar_num(off, 12, "gnu")
                    blk[24 * j + 12:24 * j + 24] = tar_num(ln, 12, "gnu")
                blk[504] = 1 if k + 21 < len(rest) else 0
                out += blk
        out += pad(data)
    if a.get("end_marker", True):
        out += bytes(2 * BLOCK)
        out += bytes(-len(out) % RECORD)
    return bytes(out)


# ================================================================ cpio (newc / crc / odc)

def build_cpio(a: Dict) -> bytes:
    fmt = a["cpio_format"]
    entries = a["entries"]
    ino: Dict[str, int] = {}
    nlink: Dict[str, int] = {}
    last_link: Dict[str, str] = {}
    for k, e in enumerate(entries, 1):
        if e["type"] == "hardlink":
            ino[e["path"]] = ino[e["target"]]
            nlink[e["target"]] = nlink.get(e["target"], 1) + 1
            last_link[e["target"]] = e["path"]
        else:
            ino[e["path"]] = k
    by_path = {e["path"]: e for e in entries}
    out = bytearray()

    def kind_mode(e: Dict) -> int:
        kind = {"file": S_IFREG, "dir": S_IFDIR, "symlink": S_IFLNK, "hardlink": S_IFREG}[e["type"]]
        return kind | e["mode"]

    def emit(name: bytes, mode: int, inode: int, links: int, mtime: int, data: bytes) -> None:
        nm = name + b"\0"
        if fmt in ("newc", "crc"):
            check = sum(data) & 0xFFFFFFFF if fmt == "crc" else 0
            fields = (inode, mode, UID if inode else 0, GID if inode else 0, links, mtime, len(data),
                      0, 0, 0, 0, len(nm), check)
            out.extend((b"070701" if fmt == "newc" else b"070702") + b"".join(b"%08X" % f for f in fields) + nm)
            out.extend(bytes(-len(out) % 4))
            out.extend(data)
            out.extend(bytes(-len(out) % 4))
        else:
            out.extend(b"070707" + b"%06o%06o%06o%06o%06o%06o%06o%011o%06o%011o" % (
                0, inode, mode, UID if inode else 0, GID if inode else 0, links, 0, mtime, len(nm), len(data)) + nm)
            out.extend(data)

    for e in entries:
        p = e["path"].rstrip("/")
        root = e["target"] if e["type"] == "hardlink" else e["path"]
        links = nlink.get(root, 2 if e["type"] == "dir" else 1)
        data = entry_data(by_path[root]) if e["type"] in ("file", "hardlink") else entry_data(e)
        if fmt in ("newc", "crc") and root in last_link and last_link[root] != e["path"]:
            data = b""  # newc: data goes with the last link only
        emit(p.encode("utf-8"), kind_mode(e), ino[e["path"]], links, e["mtime"], data)
    emit(b"TRAILER!!!", 0, 0, 1, 0, b"")
    out.extend(bytes(-len(out) % 512))
    return bytes(out)


# ================================================================ 7z (7zFormat.txt, 7-Zip 24.x)

def sz_number(v: int) -> bytes:
    if v < 0x80:
        return bytes([v])
    for n in range(1, 8):
        if v < 1 << (7 * (n + 1)):
            first = ((0xFF << (8 - n)) & 0xFF) | (v >> (8 * n))
            return bytes([first]) + (v & ((1 << (8 * n)) - 1)).to_bytes(n, "little")
    return b"\xff" + v.to_bytes(8, "little")


def sz_bits(flags: List[bool]) -> bytes:
    out = bytearray((len(flags) + 7) // 8)
    for k, f in enumerate(flags):
        if f:
            out[k // 8] |= 0x80 >> (k % 8)
    return bytes(out)


LZMA2_DICT = 1 << 20
LZMA2_PROP = 16  # (2 | (16 & 1)) << (16 // 2 + 11) = 1 MiB


def sz_coder(coder: str) -> bytes:
    if coder == "copy":
        return b"\x01\x00"                      # id size 1, id 00
    return b"\x21\x21" + sz_number(1) + bytes([LZMA2_PROP])  # id size 1 + has props, id 21


def sz_pack(coder: str, data: bytes) -> bytes:
    if coder == "copy":
        return data
    return lzma.compress(data, format=lzma.FORMAT_RAW,
                         filters=[{"id": lzma.FILTER_LZMA2, "preset": 6, "dict_size": LZMA2_DICT}])


def sz_folder_info(coder: str, pack_pos: int, packed: int, unpacked: int, crc: Optional[int]) -> bytes:
    out = b"\x06" + sz_number(pack_pos) + sz_number(1) + b"\x09" + sz_number(packed) + b"\x00"
    out += b"\x07\x0b" + sz_number(1) + b"\x00" + sz_number(1) + sz_coder(coder)
    out += b"\x0c" + sz_number(unpacked)
    if crc is not None:
        out += b"\x0a\x01" + struct.pack("<I", crc)
    return out + b"\x00"


def build_7z(a: Dict) -> bytes:
    entries = a["entries"]
    coder = a["coder"]
    streams = [entry_data(e) for e in entries if e["type"] == "file" and entry_data(e)]
    packed = b""
    header = b""
    if entries:
        unpacked = b"".join(streams)
        packed = sz_pack(coder, unpacked) if streams else b""
        h = b"\x01"
        if streams:
            h += b"\x04" + sz_folder_info(coder, 0, len(packed), len(unpacked), None)
            h += b"\x08\x0d" + sz_number(len(streams))
            h += b"\x09" + b"".join(sz_number(len(s)) for s in streams[:-1])
            h += b"\x0a\x01" + b"".join(struct.pack("<I", zlib.crc32(s)) for s in streams) + b"\x00"
            h += b"\x00"
        files = b"" + sz_number(len(entries))
        empty_stream = [not (e["type"] == "file" and entry_data(e)) for e in entries]

        def prop(pid: int, body: bytes) -> bytes:
            return bytes([pid]) + sz_number(len(body)) + body
        if any(empty_stream):
            files += prop(0x0E, sz_bits(empty_stream))
            files += prop(0x0F, sz_bits([e["type"] == "file" for e, em in zip(entries, empty_stream) if em]))
        names = b"".join(e["path"].rstrip("/").encode("utf-16-le") + b"\0\0" for e in entries)
        files += prop(0x11, b"\x00" + names)
        files += prop(0x14, b"\x01\x00" + b"".join(struct.pack("<Q", filetime(e["mtime"])) for e in entries))
        attrs = b""
        for e in entries:
            if e["type"] == "dir":
                attrs += struct.pack("<I", 0x10 | 0x8000 | ((S_IFDIR | e["mode"]) << 16))
            else:
                attrs += struct.pack("<I", 0x20 | 0x8000 | ((S_IFREG | e["mode"]) << 16))
        files += prop(0x15, b"\x01\x00" + attrs)
        h += b"\x05" + files + b"\x00\x00"
        header = h
        if a.get("encode_header"):
            hpacked = sz_pack(coder, header)
            header = b"\x17" + sz_folder_info(coder, len(packed), len(hpacked), len(header), zlib.crc32(header)) + b"\x00"
            packed += hpacked
    start = struct.pack("<QQI", len(packed) if header else 0, len(header), zlib.crc32(header) if header else 0)
    return b"7z\xbc\xaf\x27\x1c\x00\x04" + struct.pack("<I", zlib.crc32(start)) + start + packed + header


# ================================================================ Unix compress (.Z, LZW)

def compress_lzw(data: bytes, maxbits: int = 16) -> Tuple[bytes, int]:
    """Block-mode LZW as ncompress writes it, including the padding of each group of 8 codes
    when the code width changes. Clears the table as soon as it is full. Returns the bytes and
    the number of CLEAR codes written."""
    out = bytearray(b"\x1f\x9d" + bytes([0x80 | maxbits]))
    acc = nacc = 0
    group_start = len(out) * 8  # bit position where the current code width began
    pos = group_start
    n_bits, maxcode, maxmax = 9, 511, 1 << maxbits
    free_ent, clears = 257, 0
    table: Dict[Tuple[int, int], int] = {}

    def put(code: int, nb: int) -> None:
        nonlocal acc, nacc, pos
        acc |= code << nacc
        nacc += nb
        pos += nb
        while nacc >= 8:
            out.append(acc & 0xFF)
            acc >>= 8
            nacc -= 8

    def output(code: int, clear: bool = False) -> None:
        nonlocal n_bits, maxcode, group_start
        put(code, n_bits)
        if free_ent > maxcode or clear:
            group = n_bits * 8
            while (pos - group_start) % group:
                put(0, min(8, group - (pos - group_start) % group))
            group_start = pos
            if clear:
                n_bits, maxcode = 9, 511
            else:
                n_bits += 1
                maxcode = maxmax if n_bits == maxbits else (1 << n_bits) - 1

    if data:
        ent = data[0]
        for c in data[1:]:
            nxt = table.get((ent, c))
            if nxt is not None:
                ent = nxt
                continue
            output(ent)
            if free_ent < maxmax:
                table[(ent, c)] = free_ent
                free_ent += 1
            else:
                table.clear()
                free_ent = 257
                clears += 1
                output(256, clear=True)
            ent = c
        output(ent)
    if nacc:
        out.append(acc & 0xFF)
    return bytes(out), clears


# ================================================================ Zstandard frames (RFC 8878)

M64 = (1 << 64) - 1
P1, P2, P3, P4, P5 = (0x9E3779B185EBCA87, 0xC2B2AE3D27D4EB4F, 0x165667B19E3779F9,
                      0x85EBCA77C2B2AE63, 0x27D4EB2F165667C5)


def _rotl(x: int, r: int) -> int:
    return ((x << r) | (x >> (64 - r))) & M64


def xxh64(data: bytes, seed: int = 0) -> int:
    def rnd(acc: int, lane: int) -> int:
        return (_rotl((acc + lane * P2) & M64, 31) * P1) & M64

    n, i = len(data), 0
    if n >= 32:
        v = [(seed + P1 + P2) & M64, (seed + P2) & M64, seed, (seed - P1) & M64]
        while i + 32 <= n:
            for k in range(4):
                v[k] = rnd(v[k], int.from_bytes(data[i + 8 * k:i + 8 * k + 8], "little"))
            i += 32
        h = (_rotl(v[0], 1) + _rotl(v[1], 7) + _rotl(v[2], 12) + _rotl(v[3], 18)) & M64
        for k in range(4):
            h = ((h ^ rnd(0, v[k])) * P1 + P4) & M64
    else:
        h = (seed + P5) & M64
    h = (h + n) & M64
    while i + 8 <= n:
        h = (_rotl(h ^ rnd(0, int.from_bytes(data[i:i + 8], "little")), 27) * P1 + P4) & M64
        i += 8
    if i + 4 <= n:
        h = (_rotl(h ^ (int.from_bytes(data[i:i + 4], "little") * P1 & M64), 23) * P2 + P3) & M64
        i += 4
    while i < n:
        h = (_rotl(h ^ (data[i] * P5 & M64), 11) * P1) & M64
        i += 1
    h ^= h >> 33
    h = (h * P2) & M64
    h ^= h >> 29
    h = (h * P3) & M64
    return h ^ (h >> 32)


def zstd_frame(f: Dict) -> Tuple[bytes, bytes]:
    """One frame and the bytes it decodes to."""
    if "skippable" in f:
        data = expand(f["data"])
        return struct.pack("<II", 0x184D2A50 + f["skippable"], len(data)) + data, b""
    content = b""
    blocks = b""
    for k, b in enumerate(f["blocks"]):
        last = 1 if k == len(f["blocks"]) - 1 else 0
        if "raw" in b:
            d = expand(b["raw"])
            parts = [d[j:j + 131072] for j in range(0, len(d), 131072)] or [b""]
            for j, part in enumerate(parts):
                is_last = last if j == len(parts) - 1 else 0
                blocks += (is_last | (0 << 1) | (len(part) << 3)).to_bytes(3, "little") + part
            content += d
        else:
            blocks += (last | (1 << 1) | (b["size"] << 3)).to_bytes(3, "little") + bytes([b["rle"]])
            content += bytes([b["rle"]]) * b["size"]
    desc = 0x04 if f["checksum"] else 0
    if f["content_size"]:
        size = len(content)
        if size < 256:
            fcs_flag, fcs = 0, bytes([size])
        elif size < 65536 + 256:
            fcs_flag, fcs = 1, struct.pack("<H", size - 256)
        elif size < 1 << 32:
            fcs_flag, fcs = 2, struct.pack("<I", size)
        else:
            fcs_flag, fcs = 3, struct.pack("<Q", size)
        head = bytes([desc | 0x20 | (fcs_flag << 6)]) + fcs  # single segment: no window descriptor
    else:
        head = bytes([desc]) + bytes([(17 - 10) << 3])  # window 2^17 = 128 KiB
    frame = struct.pack("<I", 0xFD2FB528) + head + blocks
    if f["checksum"]:
        frame += struct.pack("<I", xxh64(content) & 0xFFFFFFFF)
    return frame, content


# ================================================================ dispatch

def xz_stream(s: Dict) -> bytes:
    check = {"none": lzma.CHECK_NONE, "crc32": lzma.CHECK_CRC32, "crc64": lzma.CHECK_CRC64,
             "sha256": lzma.CHECK_SHA256}[s["check"]]
    return lzma.compress(expand(s["content"]), format=lzma.FORMAT_XZ, check=check, preset=6)


def build_bytes(a: Dict) -> bytes:
    if a["id"] in _ARCHIVE_CACHE:
        return _ARCHIVE_CACHE[a["id"]]
    fmt = a["format"]
    if fmt == "zip":
        b = build_zip(a)
    elif fmt == "tar":
        b = build_tar(a)
    elif fmt == "cpio":
        b = build_cpio(a)
    elif fmt == "7z":
        b = build_7z(a)
    elif fmt == "gzip":
        b = build_gzip(a)
    elif fmt == "bzip2":
        b = b"".join(bz2.compress(expand(s), 9) for s in a["streams"])
    elif fmt == "xz":
        b = (bytes(a.get("padding", 0))).join(xz_stream(s) for s in a["streams"])
    elif fmt == "lzma":
        b = lzma.compress(expand(a["content"]), format=lzma.FORMAT_ALONE, preset=6)
    elif fmt == "compress":
        b, clears = compress_lzw(expand(a["content"]), a.get("maxbits", 16))
        if a["id"] == "Z01-clear-code" and not clears:
            raise SystemExit("Z01-clear-code: input too small to fill the LZW table")
    elif fmt == "zstd":
        b = b"".join(zstd_frame(f)[0] for f in a["frames"])
    else:
        raise ValueError(fmt)
    _ARCHIVE_CACHE[a["id"]] = b
    return b


# Formats whose bytes come from libbzip2/liblzma; their exact bytes may change with the library.
LIBRARY_BYTES = {"bzip2", "xz", "lzma"}


def library_dependent(a: Dict) -> bool:
    if a["format"] in LIBRARY_BYTES:
        return True
    if a["format"] == "7z" and a["coder"] == "lzma2" and a["entries"]:
        return True
    return any(e.get("method") in ("bzip2", "lzma") for e in a.get("entries", []))


# ================================================================ manifest

def decompressed(a: Dict) -> bytes:
    fmt = a["format"]
    if fmt == "gzip":
        return b"".join(expand(m["content"]) for m in a["members"])
    if fmt == "bzip2":
        return b"".join(expand(s) for s in a["streams"])
    if fmt == "xz":
        return b"".join(expand(s["content"]) for s in a["streams"])
    if fmt in ("lzma", "compress"):
        return expand(a["content"])
    if fmt == "zstd":
        return b"".join(zstd_frame(f)[1] for f in a["frames"])
    raise ValueError(fmt)


def entry_manifest(e: Dict, a: Dict) -> Dict:
    m: Dict = {}
    if "path_bytes_hex" in e:
        m["path_bytes_hex"] = e["path_bytes_hex"]
    m["path"] = e["path"]
    m["type"] = e["type"]
    m["mode"] = e["mode"]
    m["mtime"] = e["mtime"]
    if e["type"] in ("file", "symlink"):
        data = entry_data(e)
        m["size"] = len(data)
        m["sha256"] = hashlib.sha256(data).hexdigest()
    for k in ("target", "dev", "uid", "gid", "uname", "gname", "mtime_frac", "xattrs", "method", "encrypt",
              "descriptor", "comment", "extras", "host", "dos_attrs", "unsafe", "contiguous"):
        if k in e:
            m[k] = e[k]
    if a["format"] == "zip":
        m["dos_datetime"] = list(dos_datetime(e["mtime"])[2])
    c = e.get("content", {})
    if "sparse" in c:
        m["sparse_data"] = [[off, len(expand(ch))] for off, ch in c["sparse"]]
    if "archive" in c:
        m["nested"] = archive_manifest(BY_ID[c["archive"]])
    return m


def archive_manifest(a: Dict) -> Dict:
    m: Dict = {"id": a["id"], "format": a["format"]}
    if a.get("file"):
        m["file"] = a["file"]
    m["covers"] = a["covers"]
    for k in ("tar_format", "cpio_format", "coder", "encode_header", "utf8_flag", "unicode_path_extra",
              "zip64", "comment", "end_marker", "global_pax", "trailing_zeros", "padding", "maxbits"):
        if k in a:
            m[k] = a[k]
    if a.get("prefix"):
        m["prefix_bytes"] = len(expand(a["prefix"]))
    if a.get("password"):
        m["password"] = a["password"]
    data = build_bytes(a)
    m["byte_exact"] = not library_dependent(a)
    if m["byte_exact"]:
        m["bytes"] = len(data)
        m["sha256"] = hashlib.sha256(data).hexdigest()
    if "entries" in a:
        m["entry_count"] = len(a["entries"])
        m["entries"] = [entry_manifest(e, a) for e in a["entries"]]
    else:
        plain = decompressed(a)
        m["decompressed_bytes"] = len(plain)
        m["decompressed_sha256"] = hashlib.sha256(plain).hexdigest()
        if a["format"] == "gzip":
            m["members"] = [{k: v for k, v in mem.items() if k not in ("content", "deflate")} |
                            {"bytes": len(expand(mem["content"]))} for mem in a["members"]]
        if a["format"] in ("bzip2", "xz"):
            m["stream_count"] = len(a["streams"])
        if a["format"] == "xz":
            m["checks"] = [s["check"] for s in a["streams"]]
        if a["format"] == "zstd":
            m["frames"] = [{"skippable": f["skippable"], "bytes": len(expand(f["data"]))} if "skippable" in f else
                           {"blocks": len(f["blocks"]), "checksum": f["checksum"], "content_size": f["content_size"]}
                           for f in a["frames"]]
        if a.get("payload"):
            m["payload"] = archive_manifest(BY_ID[a["payload"]])
    return m


def main() -> None:
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    archives = []
    for a in SPEC["archives"]:
        if not a.get("file"):
            continue
        data = build_bytes(a)
        path = os.path.join(OUT, *a["file"].split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        archives.append(archive_manifest(a))
    by_fmt: Dict[str, int] = {}
    for m in archives:
        by_fmt[m["format"]] = by_fmt.get(m["format"], 0) + 1
    manifest = {
        "corpus": "archive-edge (hand-specified archives and compressed streams, spec-built)",
        "archive_count": len(archives),
        "by_format": dict(sorted(by_fmt.items())),
        "archives": archives,
    }
    with open(os.path.join(ROOT, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
        f.write("\n")
    total = sum(len(build_bytes(BY_ID[m["id"]])) for m in archives)
    print(f"Built {len(archives)} archives ({total:,} bytes) into {OUT}")


if __name__ == "__main__":
    main()
