#!/usr/bin/env python3
"""
verify_corpus.py — Read every archive of the archive-edge corpus back and check what comes
out against manifest.json, which records what each archive is meant to hold. Prints one
OK/BAD line per format, then ALL OK, and exits non-zero on any mismatch. Standard library
only (Python 3.12 or later).

build_corpus.py writes every container itself, so the readers here are independent of it:
zipfile, tarfile, gzip/zlib, bz2 and lzma read the data, and small readers written here from
the specifications check structure those modules hide (zip central directory and local
headers, tar header checksums and record padding, gzip header fields) and read what the
standard library can't (cpio, 7z, Unix compress, Zstandard). Nested archives are opened and
checked recursively. On Python 3.14 or later, compression.zstd also reads the .zst files.
"""

from __future__ import annotations

import bz2
import datetime as dt
import gzip
import hashlib
import io
import json
import lzma
import os
import stat
import struct
import sys
import tarfile
import zipfile
import zlib
from typing import Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.abspath(__file__))
F = os.path.join(ROOT, "formats")
MAN = json.load(open(os.path.join(ROOT, "manifest.json"), encoding="utf-8"))


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def exp_path(e: Dict) -> bytes:
    return bytes.fromhex(e["path_bytes_hex"]) if "path_bytes_hex" in e else e["path"].encode("utf-8")


# ================================================================ entry comparison
# Every reader returns a list of dicts, in archive order, with "path" as bytes and whichever of
# type/sha256/size/target/mode/mtime/... the format can carry. compare() checks the keys the
# reader returned against the manifest entry.

# Keys a reader reports only when present: for those, absence in the manifest means "must be
# absent", not "not recorded".
PRESENCE_KEYS = {"zip": {"encrypt", "descriptor", "comment"},
                 "tar": {"contiguous", "mtime_frac", "xattrs", "sparse_data"}}


def compare(got: List[Dict], exp: List[Dict], strip_slash: bool, presence=frozenset()) -> List[str]:
    probs = []
    if len(got) != len(exp):
        probs.append(f"{len(got)} entries, expected {len(exp)}: "
                     f"{[g['path'] for g in got]}")
        return probs
    for g, e in zip(got, exp):
        p = exp_path(e)
        if strip_slash:
            p = p.rstrip(b"/")
        label = p.decode("utf-8", "backslashreplace")
        if g["path"] != p:
            probs.append(f"path {g['path']!r}, expected {p!r}")
            continue
        for key in presence:
            if (g.get(key) or None) != (e.get(key) or None):
                probs.append(f"{label}: {key} {g.get(key)!r}, expected {e.get(key)!r}")
        for key, val in g.items():
            if key in ("path", "_data") or key in presence:
                continue
            want = e.get(key) if key != "type" else e["type"]
            if key == "sha256" and e["type"] == "symlink":
                continue  # symlinks are compared by target
            if key == "size" and e["type"] not in ("file",):
                continue
            if key == "target" and e["type"] not in ("symlink", "hardlink"):
                continue
            if key in ("uid", "gid") and want is None:
                want = 1000
            if key in ("uname", "gname") and want is None:
                want = "corpus"
            if want is None and key != "type":
                continue
            if val != want:
                probs.append(f"{label}: {key} {val!r}, expected {want!r}")
    return probs


def check_nested(got: List[Dict], exp: List[Dict]) -> List[str]:
    probs = []
    for g, e in zip(got, exp):
        if "nested" in e and "_data" in g:
            probs += [f"{e['path']} > {p}" for p in verify_bytes(e["nested"], g["_data"])]
    return probs


# ================================================================ ZIP

def zip_structure(data: bytes, m: Dict) -> Tuple[List[Dict], List[str]]:
    """Walk EOCD -> (Zip64) -> central directory -> local headers. Returns per-entry facts."""
    probs: List[str] = []
    k = data.rfind(b"PK\x05\x06")
    if k < 0:
        return [], ["no end of central directory record"]
    _, disk, cd_disk, n_here, n, cd_size, cd_off, clen = struct.unpack("<IHHHHIIH", data[k:k + 22])
    comment = data[k + 22:k + 22 + clen]
    if comment.decode("utf-8") != m.get("comment", ""):
        probs.append(f"archive comment {comment!r}")
    if m.get("zip64"):
        if (n, cd_size, cd_off) != (0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF):
            probs.append("zip64: classic EOCD fields are not 0xFFFF/0xFFFFFFFF")
        sig, _d, z64_off, _t = struct.unpack("<IIQI", data[k - 20:k])
        if sig != 0x07064B50:
            return [], probs + ["zip64 locator missing"]
        if data[z64_off:z64_off + 4] != b"PK\x06\x06":
            return [], probs + ["zip64 EOCD record missing"]
        n, cd_size, cd_off = struct.unpack("<QQQ", data[z64_off + 32:z64_off + 56])
    elif data[k - 20:k - 16] == b"PK\x06\x07":
        probs.append("unexpected zip64 locator")
    shift = m.get("prefix_bytes", 0)
    expected_cd = k - cd_size - (56 + 20 if m.get("zip64") else 0)
    if expected_cd != cd_off:
        probs.append(f"central directory at {expected_cd}, record says {cd_off}")
    out = []
    p = cd_off
    for _ in range(n):
        (sig, made_by, need, flags, method, mt, md, crc, csize, usize, nlen, xlen, clen2, _ds, _ia, ext,
         off) = struct.unpack("<IHHHHHHIIIHHHHHII", data[p:p + 46])
        if sig != 0x02014B50:
            return out, probs + [f"bad central header signature at {p}"]
        name = data[p + 46:p + 46 + nlen]
        extra = data[p + 46 + nlen:p + 46 + nlen + xlen]
        ecomment = data[p + 46 + nlen + xlen:p + 46 + nlen + xlen + clen2]
        p += 46 + nlen + xlen + clen2
        fields = {}
        q = 0
        while q + 4 <= len(extra):
            fid, flen = struct.unpack("<HH", extra[q:q + 4])
            fields[fid] = extra[q + 4:q + 4 + flen]
            q += 4 + flen
        if 0x0001 in fields:
            z = fields[0x0001]
            vals = list(struct.unpack("<" + "Q" * (len(z) // 8), z))
            if usize == 0xFFFFFFFF:
                usize = vals.pop(0)
            if csize == 0xFFFFFFFF:
                csize = vals.pop(0)
            if off == 0xFFFFFFFF:
                off = vals.pop(0)
        elif m.get("zip64"):
            probs.append(f"{name!r}: no zip64 extra in the central header")
        if flags & 0x800:
            text = name.decode("utf-8")
        else:
            text = name.decode("cp437")
        if 0x7075 in fields:
            up = fields[0x7075]
            if up[0] != 1 or struct.unpack("<I", up[1:5])[0] != zlib.crc32(name):
                probs.append(f"{name!r}: 0x7075 field version or name CRC wrong")
            else:
                text = up[5:].decode("utf-8")
        # local header
        lsig, lneed, lflags, lmethod, lmt, lmd, lcrc, lcsize, lusize, lnlen, lxlen = \
            struct.unpack("<IHHHHHIIIHH", data[off:off + 30])
        if lsig != 0x04034B50:
            probs.append(f"{text}: no local header at offset {off} (prefix {shift})")
            continue
        lname = data[off + 30:off + 30 + lnlen]
        if lname != name or lflags != flags or lmethod != method:
            probs.append(f"{text}: local header disagrees with central (name/flags/method)")
        dstart = off + 30 + lnlen + lxlen
        if flags & 0x08:
            if (lcrc, lcsize, lusize) != (0, 0, 0):
                probs.append(f"{text}: bit 3 set but local CRC/sizes are not zero")
            d = dstart + csize
            signed = data[d:d + 4] == b"PK\x07\x08"
            if signed:
                d += 4
            dcrc, dcs, dus = struct.unpack("<III", data[d:d + 12])
            if (dcrc, dcs, dus) != (crc, csize, usize):
                probs.append(f"{text}: data descriptor disagrees with central header")
            descriptor = "signed" if signed else "unsigned"
        else:
            descriptor = None
            if m.get("zip64"):
                if (lcsize, lusize) != (0xFFFFFFFF, 0xFFFFFFFF):
                    probs.append(f"{text}: zip64 local sizes not 0xFFFFFFFF")
            elif (lcrc, lcsize, lusize) != (crc, csize, usize):
                probs.append(f"{text}: local CRC/sizes disagree with central")
        out.append({"name": text, "raw_name": name, "flags": flags, "method": method, "made_by": made_by,
                    "ext": ext, "fields": fields, "comment": ecomment, "descriptor": descriptor,
                    "dos": (mt, md)})
    if p != cd_off + cd_size:
        probs.append("central directory size field is wrong")
    if shift and out and struct.unpack("<I", data[cd_off + 42:cd_off + 46])[0] != shift and not m.get("zip64"):
        probs.append(f"first local header is not right after the {shift}-byte prefix")
    return out, probs


METHOD_NAMES = {0: "store", 8: "deflate", 12: "bzip2", 14: "lzma"}


def read_zip(data: bytes, m: Dict) -> Tuple[List[Dict], List[str]]:
    facts, probs = zip_structure(data, m)
    got = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        infos = z.infolist()
        if len(infos) != len(facts):
            return [], probs + [f"zipfile sees {len(infos)} entries, central directory {len(facts)}"]
        for info, fact in zip(infos, facts):
            g: Dict = {"path": fact["name"].encode("utf-8")}
            unix = fact["made_by"] >> 8 == 3
            mode = fact["ext"] >> 16
            if unix and stat.S_ISLNK(mode):
                g["type"] = "symlink"
            elif (unix and stat.S_ISDIR(mode)) or (not unix and fact["ext"] & 0x10):
                g["type"] = "dir"
            else:
                g["type"] = "file"
            if unix:
                g["mode"] = stat.S_IMODE(mode)
            else:
                g["dos_attrs"] = fact["ext"] & 0xFF
            mt, md = fact["dos"]
            g["dos_datetime"] = [(md >> 9) + 1980, (md >> 5) & 15, md & 31, mt >> 11, (mt >> 5) & 63, (mt & 31) * 2]
            if tuple(g["dos_datetime"]) != info.date_time:
                probs.append(f"{fact['name']}: zipfile date_time {info.date_time} vs header {g['dos_datetime']}")
            if g["type"] != "dir":
                g["method"] = METHOD_NAMES.get(fact["method"], fact["method"])
            if fact["flags"] & 1:
                g["encrypt"] = True
            if fact["descriptor"]:
                g["descriptor"] = fact["descriptor"]
            if fact["comment"]:
                g["comment"] = fact["comment"].decode("utf-8" if fact["flags"] & 0x800 else "cp437")
            ut = fact["fields"].get(0x5455)
            if ut:
                g["_ut"] = struct.unpack("<i", ut[1:5])[0]
            nt = fact["fields"].get(0x000A)
            if nt:
                g["_ntfs"] = struct.unpack("<Q", nt[8:16])[0] // 10_000_000 - 11644473600
            if g["type"] in ("file", "symlink"):
                body = z.read(info, pwd=m.get("password", "").encode() or None)
                if g["type"] == "symlink":
                    g["target"] = body.decode("utf-8")
                else:
                    g["size"], g["sha256"], g["_data"] = len(body), sha(body), body
            got.append(g)
    # Expected flag bit 11 per archive setting.
    if m.get("utf8_flag") is True and any(not f["flags"] & 0x800 for f in facts):
        probs.append("utf8_flag: an entry lacks general purpose bit 11")
    if m.get("utf8_flag") is False and any(f["flags"] & 0x800 for f in facts):
        probs.append("an entry has bit 11 set where cp437 is expected")
    return got, probs


def check_zip_times(got: List[Dict], exp: List[Dict]) -> List[str]:
    probs = []
    for g, e in zip(got, exp):
        if "_ut" in g and g.pop("_ut") != e["mtime"]:
            probs.append(f"{e['path']}: 0x5455 mtime differs")
        if "_ntfs" in g and g.pop("_ntfs") != e["mtime"]:
            probs.append(f"{e['path']}: NTFS mtime differs")
        for k in ("_ut", "_ntfs"):
            g.pop(k, None)
    return probs


# ================================================================ tar

TAR_TYPES = {tarfile.REGTYPE: "file", tarfile.AREGTYPE: "file", tarfile.CONTTYPE: "file",
             tarfile.GNUTYPE_SPARSE: "file", tarfile.DIRTYPE: "dir", tarfile.SYMTYPE: "symlink",
             tarfile.LNKTYPE: "hardlink", tarfile.FIFOTYPE: "fifo", tarfile.CHRTYPE: "chardev",
             tarfile.BLKTYPE: "blockdev"}


def tar_structure(data: bytes, m: Dict) -> List[str]:
    """Walk the headers by hand: checksums, magic, end marker, record padding."""
    probs = []
    pos, headers = 0, 0
    fmt = m.get("tar_format", "ustar")
    while pos + 512 <= len(data):
        h = data[pos:pos + 512]
        if h == bytes(512):
            if data[pos + 512:pos + 1024] != bytes(512):
                probs.append("only one zero block at the end")
            if any(data[pos:]):
                probs.append("non-zero bytes after the end marker")
            if len(data) % 10240:
                probs.append(f"length {len(data)} is not a multiple of 10240")
            if m.get("end_marker") is False:
                probs.append("end marker present but not expected")
            break
        headers += 1
        stored = int(h[148:156].split(b"\0")[0].strip() or b"0", 8)
        if stored != sum(h[:148]) + 256 + sum(h[156:]):
            probs.append(f"header checksum wrong at offset {pos}")
        magic = h[257:265]
        want = {"gnu": b"ustar  \0", "v7": bytes(8)}.get(fmt, b"ustar\x0000")
        if h[156:157] not in (b"x", b"g") and magic != want:
            probs.append(f"magic {magic!r} at offset {pos}, expected {want!r}")
        raw = h[124:136]
        size = int.from_bytes(raw[1:], "big") if raw[0] & 0x80 else int(raw.split(b"\0")[0].strip() or b"0", 8)
        if h[156:157] in (b"1", b"2", b"3", b"4", b"5", b"6"):
            size = 0
        pos += 512
        if h[156:157] == b"S" and h[482]:
            while True:
                ext = data[pos:pos + 512]
                pos += 512
                if not ext[504]:
                    break
        pos += -(-size // 512) * 512
    else:
        if m.get("end_marker", True):
            probs.append("archive ends without the two zero blocks")
    if pos > len(data):
        probs.append("last entry's data runs past the end of the file")
    return probs


def read_tar(data: bytes, m: Dict) -> Tuple[List[Dict], List[str]]:
    probs = tar_structure(data, m)
    got = []
    fmt = m.get("tar_format")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:", encoding="utf-8", errors="surrogateescape") as t:
        for ti in t:
            g: Dict = {"path": ti.name.encode("utf-8", "surrogateescape"), "type": TAR_TYPES.get(ti.type, ti.type),
                       "mode": ti.mode, "mtime": int(ti.mtime), "uid": ti.uid, "gid": ti.gid}
            if fmt != "v7":
                g["uname"], g["gname"] = ti.uname, ti.gname
            if ti.type == tarfile.CONTTYPE:
                g["contiguous"] = True
            if ti.issym() or ti.islnk():
                g["target"] = ti.linkname
            if ti.ischr() or ti.isblk():
                g["dev"] = [ti.devmajor, ti.devminor]
            if "mtime" in ti.pax_headers and "." in ti.pax_headers["mtime"]:
                g["mtime_frac"] = ti.pax_headers["mtime"]
            xattrs = {k[len("SCHILY.xattr."):]: v for k, v in ti.pax_headers.items() if k.startswith("SCHILY.xattr.")}
            if xattrs:
                g["xattrs"] = xattrs
            if ti.isfile():
                body = t.extractfile(ti).read()
                g["size"], g["sha256"], g["_data"] = len(body), sha(body), body
                if ti.sparse is not None:
                    g["sparse_data"] = [[o, n] for o, n in ti.sparse if n]
            got.append(g)
    return got, probs


# ================================================================ cpio (newc, crc, odc)

def read_cpio(data: bytes, m: Dict) -> Tuple[List[Dict], List[str]]:
    probs, raw = [], []
    pos = 0
    fmt = m["cpio_format"]
    while True:
        magic = data[pos:pos + 6]
        if magic in (b"070701", b"070702"):
            f = [int(data[pos + 6 + 8 * k:pos + 14 + 8 * k], 16) for k in range(13)]
            ino, mode, uid, gid, nlink, mtime, fsize, _a, _b, _c, _d, nsize, check = f
            name = data[pos + 110:pos + 110 + nsize - 1]
            pos += 110 + nsize
            pos += -pos % 4
            body = data[pos:pos + fsize]
            pos += fsize
            pos += -pos % 4
            if magic == b"070702" and sum(body) & 0xFFFFFFFF != check:
                probs.append(f"{name!r}: crc check field wrong")
            if magic != {"newc": b"070701", "crc": b"070702"}.get(fmt):
                probs.append(f"{name!r}: magic {magic!r}")
        elif magic == b"070707":
            h = data[pos + 6:pos + 76]
            vals = [int(h[a:b], 8) for a, b in ((0, 6), (6, 12), (12, 18), (18, 24), (24, 30), (30, 36),
                                                (36, 42), (42, 53), (53, 59), (59, 70))]
            _dev, ino, mode, uid, gid, nlink, _rdev, mtime, nsize, fsize = vals
            name = data[pos + 76:pos + 76 + nsize - 1]
            pos += 76 + nsize
            body = data[pos:pos + fsize]
            pos += fsize
            if fmt != "odc":
                probs.append("odc header in a newc archive")
        else:
            probs.append(f"bad cpio magic {magic!r} at {pos}")
            break
        if name == b"TRAILER!!!":
            break
        raw.append((name, ino, mode, uid, gid, nlink, mtime, body))
    if len(data) % 512 or any(data[pos:]):
        probs.append("not zero-padded to a 512-byte boundary after the trailer")
    # Hard links: entries sharing an inode. newc keeps the data on the last link only.
    data_of: Dict[int, bytes] = {}
    first: Dict[int, bytes] = {}
    for name, ino, mode, *_rest, body in raw:
        if stat.S_ISREG(mode) and body:
            data_of[ino] = body
    got = []
    for name, ino, mode, uid, gid, nlink, mtime, body in raw:
        g: Dict = {"path": name, "mode": stat.S_IMODE(mode), "mtime": mtime, "uid": uid, "gid": gid}
        if stat.S_ISDIR(mode):
            g["type"] = "dir"
        elif stat.S_ISLNK(mode):
            g["type"], g["target"] = "symlink", body.decode("utf-8")
        elif ino in first:
            g["type"], g["target"] = "hardlink", first[ino].decode("utf-8")
            if fmt in ("newc", "crc") and body and body != data_of.get(ino):
                probs.append(f"{name!r}: hard link data differs")
        else:
            first[ino] = name
            content = data_of.get(ino, b"")
            g["type"], g["size"], g["sha256"] = "file", len(content), sha(content)
            g["_nlink"] = nlink
        got.append(g)
    links = {}
    for g in got:
        if g["type"] == "hardlink":
            links[g["target"]] = links.get(g["target"], 1) + 1
    for g in got:
        n = g.pop("_nlink", None)
        if n is not None and n != links.get(g["path"].decode("utf-8"), 1):
            probs.append(f"{g['path']!r}: nlink {n}, expected {links.get(g['path'].decode(), 1)}")
    return got, probs


# ================================================================ 7z

class SzReader:
    def __init__(self, b: bytes):
        self.b, self.p = b, 0

    def byte(self) -> int:
        v = self.b[self.p]
        self.p += 1
        return v

    def take(self, n: int) -> bytes:
        v = self.b[self.p:self.p + n]
        self.p += n
        return v

    def num(self) -> int:
        first = self.byte()
        mask, n = 0x80, 0
        while n < 8 and first & mask:
            n += 1
            mask >>= 1
        low = int.from_bytes(self.take(n), "little")
        high = first & (mask - 1) if n < 8 else 0
        return low | (high << (8 * n))

    def bits(self, n: int) -> List[bool]:
        raw = self.take((n + 7) // 8)
        return [bool(raw[k // 8] & (0x80 >> (k % 8))) for k in range(n)]


def _expect_byte(r: SzReader, expected: int, label: str) -> None:
    got = r.byte()
    if got != expected:
        raise ValueError(f"7z expected {label} ({expected:#04x}), got {got:#04x}")


def sz_streams_info(r: SzReader) -> Dict:
    info: Dict = {"pack_sizes": [], "folders": [], "unpack_sizes": [], "folder_crcs": {},
                  "num_unpack": None, "sub_sizes": None, "sub_crcs": None}
    while True:
        pid = r.byte()
        if pid == 0x00:
            return info
        if pid == 0x06:
            info["pack_pos"] = r.num()
            n = r.num()
            while (sub := r.byte()) != 0:
                if sub == 0x09:
                    info["pack_sizes"] = [r.num() for _ in range(n)]
                else:
                    raise ValueError(f"PackInfo property {sub:#x}")
        elif pid == 0x07:
            _expect_byte(r, 0x0B, "kFolder")
            nf = r.num()
            _expect_byte(r, 0, "external=0")
            for _ in range(nf):
                coders = []
                for _c in range(r.num()):
                    flag = r.byte()
                    cid = r.take(flag & 0x0F)
                    if flag & 0x10:
                        raise ValueError("complex coders are not used here")
                    props = r.take(r.num()) if flag & 0x20 else b""
                    coders.append((cid, props))
                if len(coders) != 1:
                    raise ValueError("only single-coder folders are read")
                info["folders"].append(coders[0])
            _expect_byte(r, 0x0C, "kCodersUnPackSize")
            info["unpack_sizes"] = [r.num() for _ in range(nf)]
            while (sub := r.byte()) != 0:
                if sub == 0x0A:
                    defined = [True] * nf if r.byte() else r.bits(nf)
                    for k in range(nf):
                        if defined[k]:
                            info["folder_crcs"][k] = struct.unpack("<I", r.take(4))[0]
                else:
                    raise ValueError(f"UnpackInfo property {sub:#x}")
        elif pid == 0x08:
            nf = len(info["folders"])
            num = [1] * nf
            sizes: List[List[int]] = []
            while (sub := r.byte()) != 0:
                if sub == 0x0D:
                    num = [r.num() for _ in range(nf)]
                elif sub == 0x09:
                    for k in range(nf):
                        s = [r.num() for _ in range(num[k] - 1)]
                        sizes.append(s + [info["unpack_sizes"][k] - sum(s)])
                elif sub == 0x0A:
                    total = sum(num)
                    defined = [True] * total if r.byte() else r.bits(total)
                    info["sub_crcs"] = [struct.unpack("<I", r.take(4))[0] if d else None for d in defined]
                else:
                    raise ValueError(f"SubStreamsInfo property {sub:#x}")
            info["num_unpack"] = num
            info["sub_sizes"] = sizes or [[s] for s in info["unpack_sizes"]]
        else:
            raise ValueError(f"StreamsInfo property {pid:#x}")


def sz_decode(cid: bytes, props: bytes, packed: bytes, size: int) -> bytes:
    if cid == b"\x00":
        return packed[:size]
    if cid == b"\x21":
        p = props[0]
        dsize = (2 | (p & 1)) << (p // 2 + 11)
        return lzma.decompress(packed, format=lzma.FORMAT_RAW,
                               filters=[{"id": lzma.FILTER_LZMA2, "dict_size": dsize}])[:size]
    raise ValueError(f"coder {cid.hex()} not read here")


def sz_unpack(data: bytes, info: Dict) -> List[bytes]:
    out = []
    pos = 32 + info.get("pack_pos", 0)
    for k, (cid, props) in enumerate(info["folders"]):
        packed = data[pos:pos + info["pack_sizes"][k]]
        pos += info["pack_sizes"][k]
        out.append(sz_decode(cid, props, packed, info["unpack_sizes"][k]))
    return out


def read_7z(data: bytes, m: Dict) -> Tuple[List[Dict], List[str]]:
    probs: List[str] = []
    if data[:6] != b"7z\xbc\xaf\x27\x1c":
        return [], ["no 7z signature"]
    start_crc = struct.unpack("<I", data[8:12])[0]
    if zlib.crc32(data[12:32]) != start_crc:
        probs.append("start header CRC wrong")
    off, size, crc = struct.unpack("<QQI", data[12:32])
    if size == 0:
        return [], probs + ([] if len(data) == 32 else ["bytes after an empty 7z"])
    header = data[32 + off:32 + off + size]
    if zlib.crc32(header) != crc:
        probs.append("next header CRC wrong")
    if 32 + off + size != len(data):
        probs.append("next header does not end the file")
    encoded = header[0] == 0x17
    if encoded:
        r = SzReader(header)
        r.byte()
        hinfo = sz_streams_info(r)
        header = sz_unpack(data, hinfo)[0]
        if zlib.crc32(header) != hinfo["folder_crcs"].get(0):
            probs.append("encoded header CRC wrong")
    if bool(m.get("encode_header")) != encoded:
        probs.append(f"header encoded={encoded}, expected {bool(m.get('encode_header'))}")
    r = SzReader(header)
    _expect_byte(r, 0x01, "kHeader")
    streams: List[bytes] = []
    pid = r.byte()
    if pid == 0x04:
        info = sz_streams_info(r)
        coders = {"copy": b"\x00", "lzma2": b"\x21"}
        for cid, _p in info["folders"]:
            if cid != coders[m["coder"]]:
                probs.append(f"coder {cid.hex()}, expected {m['coder']}")
        folders = sz_unpack(data, info)
        crcs = iter(info["sub_crcs"] or [])
        for k, fdata in enumerate(folders):
            pos = 0
            for s in info["sub_sizes"][k]:
                part = fdata[pos:pos + s]
                pos += s
                want = next(crcs, None)
                if want is not None and zlib.crc32(part) != want:
                    probs.append(f"substream CRC wrong (folder {k})")
                streams.append(part)
        pid = r.byte()
    files: List[Dict] = []
    if pid == 0x05:
        n = r.num()
        empty_stream, empty_file = [False] * n, []
        names, mtimes, attrs = [], [None] * n, [None] * n
        while (prop := r.byte()) != 0:
            size = r.num()
            body = SzReader(r.take(size))
            if prop == 0x0E:
                empty_stream = body.bits(n)
            elif prop == 0x0F:
                empty_file = body.bits(sum(empty_stream))
            elif prop == 0x11:
                _expect_byte(body, 0, "kName external=0")
                names = body.b[1:].decode("utf-16-le").split("\0")[:n]
            elif prop in (0x14, 0x15):
                defined = [True] * n if body.byte() else body.bits(n)
                _expect_byte(body, 0, "time/attr external=0")
                for k in range(n):
                    if defined[k]:
                        if prop == 0x14:
                            mtimes[k] = struct.unpack("<Q", body.take(8))[0]
                        else:
                            attrs[k] = struct.unpack("<I", body.take(4))[0]
            # anything else (kDummy, times we don't check) is skipped by its size
        _expect_byte(r, 0, "kEnd")
        si, ei = iter(streams), 0
        for k in range(n):
            g: Dict = {"path": names[k].encode("utf-8")}
            a = attrs[k]
            if empty_stream[k]:
                is_file = empty_file[ei] if ei < len(empty_file) else False
                ei += 1
                body_b = b""
            else:
                is_file, body_b = True, next(si)
            if a is not None and a & 0x10:
                is_file = False
            g["type"] = "file" if is_file else "dir"
            if is_file:
                g["size"], g["sha256"], g["_data"] = len(body_b), sha(body_b), body_b
            if mtimes[k] is not None:
                if mtimes[k] % 10_000_000:
                    probs.append(f"{names[k]}: sub-second mtime")
                g["mtime"] = mtimes[k] // 10_000_000 - 11644473600
            if a is not None and a & 0x8000:
                g["mode"] = stat.S_IMODE(a >> 16)
            files.append(g)
    return files, probs


# ================================================================ gzip

def read_gzip(data: bytes, m: Dict) -> Tuple[bytes, List[str]]:
    probs, members, out = [], [], b""
    pos = 0
    while pos < len(data):
        if data[pos:pos + 2] != b"\x1f\x8b":
            rest = data[pos:]
            if any(rest):
                probs.append(f"{len(rest)} trailing bytes that are not zero")
            elif len(rest) != m.get("trailing_zeros", 0):
                probs.append(f"{len(rest)} trailing zero bytes, expected {m.get('trailing_zeros', 0)}")
            break
        start = pos
        flg = data[pos + 3]
        mtime = struct.unpack("<I", data[pos + 4:pos + 8])[0]
        mem: Dict = {"mtime": mtime, "os": data[pos + 9]}
        pos += 10
        if flg & 0x04:
            xlen = struct.unpack("<H", data[pos:pos + 2])[0]
            x = data[pos + 2:pos + 2 + xlen]
            subs, q = [], 0
            while q < len(x):
                ln = struct.unpack("<H", x[q + 2:q + 4])[0]
                subs.append([x[q:q + 2].decode("ascii"), x[q + 4:q + 4 + ln].hex()])
                q += 4 + ln
            mem["extra"] = subs
            pos += 2 + xlen
        for bit, key in ((0x08, "name"), (0x10, "comment")):
            if flg & bit:
                end = data.index(b"\0", pos)
                mem[key] = data[pos:end].decode("latin-1")
                pos = end + 1
        if flg & 0x02:
            if struct.unpack("<H", data[pos:pos + 2])[0] != zlib.crc32(data[start:pos]) & 0xFFFF:
                probs.append("FHCRC wrong")
            mem["hcrc"] = True
            pos += 2
        d = zlib.decompressobj(-15)
        plain = d.decompress(data[pos:])
        if not d.eof:
            probs.append("deflate stream not terminated")
            break
        pos = len(data) - len(d.unused_data)
        crc, isize = struct.unpack("<II", data[pos:pos + 8])
        pos += 8
        if crc != zlib.crc32(plain) or isize != len(plain) & 0xFFFFFFFF:
            probs.append("member CRC32/ISIZE wrong")
        mem["bytes"] = len(plain)
        members.append(mem)
        out += plain
    exp = m["members"]
    if len(members) != len(exp):
        probs.append(f"{len(members)} members, expected {len(exp)}")
    for k, (g, e) in enumerate(zip(members, exp)):
        for key in set(g) | set(e):
            want = e.get(key, {"mtime": 0, "os": 3}.get(key))
            if g.get(key) != want:
                probs.append(f"member {k + 1}: {key} {g.get(key)!r}, expected {want!r}")
    try:
        if gzip.decompress(data[:len(data) - m.get("trailing_zeros", 0)]) != out:
            probs.append("gzip module disagrees with the member walk")
    except Exception as e:
        probs.append(f"gzip module: {e}")
    return out, probs


# ================================================================ bzip2, xz, lzma alone

def read_bzip2(data: bytes, m: Dict) -> Tuple[bytes, List[str]]:
    out, n, rest = b"", 0, data
    while rest:
        d = bz2.BZ2Decompressor()
        out += d.decompress(rest)
        n += 1
        rest = d.unused_data
    probs = [] if n == m["stream_count"] else [f"{n} streams, expected {m['stream_count']}"]
    if bz2.decompress(data) != out:
        probs.append("bz2.decompress disagrees")
    return out, probs


XZ_CHECKS = {0: "none", 1: "crc32", 4: "crc64", 10: "sha256"}


def read_xz(data: bytes, m: Dict) -> Tuple[bytes, List[str]]:
    probs, out, checks, rest, padding = [], b"", [], data, 0
    while rest:
        if rest[:6] != b"\xfd7zXZ\0":
            probs.append("missing xz stream header")
            break
        checks.append(XZ_CHECKS.get(rest[7] & 0x0F, rest[7]))
        d = lzma.LZMADecompressor(format=lzma.FORMAT_XZ)
        out += d.decompress(rest)
        rest = d.unused_data
        k = len(rest) - len(rest.lstrip(b"\0"))
        if k % 4:
            probs.append("stream padding is not a multiple of 4")
        padding += k
        rest = rest[k:]
    if checks != m["checks"]:
        probs.append(f"checks {checks}, expected {m['checks']}")
    if padding != m.get("padding", 0):
        probs.append(f"{padding} bytes of stream padding, expected {m.get('padding', 0)}")
    return out, probs


def read_lzma(data: bytes, m: Dict) -> Tuple[bytes, List[str]]:
    probs = []
    if data[5:13] != b"\xff" * 8:
        probs.append("LZMA alone header gives a size; expected unknown (-1) with an end marker")
    return lzma.decompress(data, format=lzma.FORMAT_ALONE), probs


# ================================================================ Unix compress (.Z)

def read_compress(data: bytes, m: Dict) -> Tuple[bytes, List[str]]:
    """LZW decoder after the description in ncompress/gzip: codes LSB first, width 9 up to the
    header's maximum, each width used for whole groups of 8 codes."""
    if data[:2] != b"\x1f\x9d":
        return b"", ["no .Z magic"]
    maxbits, block = data[2] & 0x1F, bool(data[2] & 0x80)
    bits = int.from_bytes(data[3:], "little")
    total = (len(data) - 3) * 8
    pos = seg = 0
    n_bits = 9
    dictionary: List[bytes] = [bytes([k]) for k in range(256)] + [b""]
    prev: Optional[bytes] = None
    out = bytearray()
    clears = 0

    def align() -> None:
        nonlocal pos, seg
        group = n_bits * 8
        pos += -(pos - seg) % group
        seg = pos

    while pos + n_bits <= total:
        code = (bits >> pos) & ((1 << n_bits) - 1)
        pos += n_bits
        if block and code == 256:
            align()
            n_bits = 9
            dictionary = dictionary[:257]
            prev = None
            clears += 1
            continue
        if code < len(dictionary):
            entry = dictionary[code]
        elif code == len(dictionary) and prev is not None:
            entry = prev + prev[:1]
        else:
            return bytes(out), [f"bad LZW code {code} at bit {pos}"]
        out += entry
        if prev is not None and len(dictionary) < (1 << maxbits):
            dictionary.append(prev + entry[:1])
        prev = entry
        if len(dictionary) > (1 << n_bits) - 1 and n_bits < maxbits:
            align()
            n_bits += 1
    probs = []
    if m["id"] == "Z01-clear-code" and not clears:
        probs.append("no CLEAR code found")
    if maxbits != m.get("maxbits", maxbits):
        probs.append(f"maxbits {maxbits}")
    return bytes(out), probs


# ================================================================ Zstandard (raw/RLE blocks)

def _xxh64(data: bytes) -> int:
    M = (1 << 64) - 1
    p1, p2, p3, p4, p5 = (11400714785074694791, 14029467366897019727, 1609587929392839161,
                          9650029242287828579, 2870177450012600261)

    def rotl(x, r):
        return ((x << r) | (x >> (64 - r))) & M

    def rnd(acc, lane):
        return rotl((acc + lane * p2) & M, 31) * p1 & M

    n, i = len(data), 0
    if n >= 32:
        v1, v2, v3, v4 = (p1 + p2) & M, p2, 0, (-p1) & M
        while i + 32 <= n:
            l1, l2, l3, l4 = struct.unpack("<4Q", data[i:i + 32])
            v1, v2, v3, v4 = rnd(v1, l1), rnd(v2, l2), rnd(v3, l3), rnd(v4, l4)
            i += 32
        h = (rotl(v1, 1) + rotl(v2, 7) + rotl(v3, 12) + rotl(v4, 18)) & M
        for v in (v1, v2, v3, v4):
            h = ((h ^ rnd(0, v)) * p1 + p4) & M
    else:
        h = p5
    h = (h + n) & M
    while i + 8 <= n:
        h = (rotl(h ^ rnd(0, struct.unpack("<Q", data[i:i + 8])[0]), 27) * p1 + p4) & M
        i += 8
    if i + 4 <= n:
        h = (rotl(h ^ (struct.unpack("<I", data[i:i + 4])[0] * p1 & M), 23) * p2 + p3) & M
        i += 4
    for c in data[i:]:
        h = rotl(h ^ (c * p5 & M), 11) * p1 & M
    h = ((h ^ (h >> 33)) * p2) & M
    h = ((h ^ (h >> 29)) * p3) & M
    return h ^ (h >> 32)


def read_zstd(data: bytes, m: Dict) -> Tuple[bytes, List[str]]:
    probs, out, frames, pos = [], b"", [], 0
    while pos < len(data):
        magic = struct.unpack("<I", data[pos:pos + 4])[0]
        if 0x184D2A50 <= magic <= 0x184D2A5F:
            n = struct.unpack("<I", data[pos + 4:pos + 8])[0]
            frames.append({"skippable": magic - 0x184D2A50, "bytes": n})
            pos += 8 + n
            continue
        if magic != 0xFD2FB528:
            probs.append(f"bad frame magic at {pos}")
            break
        fhd = data[pos + 4]
        pos += 5
        fcs_flag, single, has_sum, did = fhd >> 6, fhd >> 5 & 1, fhd >> 2 & 1, fhd & 3
        if fhd & 0x08:
            probs.append("reserved bit set")
        if not single:
            pos += 1  # window descriptor
        pos += (0, 1, 2, 4)[did]
        fcs_len = (1 if single else 0, 2, 4, 8)[fcs_flag]
        fcs = int.from_bytes(data[pos:pos + fcs_len], "little") if fcs_len else None
        if fcs_len == 2:
            fcs += 256
        pos += fcs_len
        content, blocks = b"", 0
        while True:
            bh = int.from_bytes(data[pos:pos + 3], "little")
            pos += 3
            last, btype, bsize = bh & 1, bh >> 1 & 3, bh >> 3
            blocks += 1
            if btype == 0:
                content += data[pos:pos + bsize]
                pos += bsize
            elif btype == 1:
                content += data[pos:pos + 1] * bsize
                pos += 1
            else:
                return out, probs + [f"block type {btype}: compressed blocks are not read here"]
            if last:
                break
        if fcs is not None and fcs != len(content):
            probs.append(f"frame content size {fcs}, decoded {len(content)}")
        if has_sum:
            if struct.unpack("<I", data[pos:pos + 4])[0] != _xxh64(content) & 0xFFFFFFFF:
                probs.append("frame checksum wrong")
            pos += 4
        frames.append({"blocks": blocks, "checksum": bool(has_sum), "content_size": fcs is not None})
        out += content
    if "frames" in m:
        # a raw block longer than 128 KiB is split, so compare block counts only for small frames
        for g, e in zip(frames, m["frames"]):
            if "skippable" in e and g != e:
                probs.append(f"skippable frame {g}, expected {e}")
            if "blocks" in e and (g.get("checksum"), g.get("content_size")) != (e["checksum"], e["content_size"]):
                probs.append(f"frame flags {g}, expected {e}")
        if len(frames) != len(m["frames"]):
            probs.append(f"{len(frames)} frames, expected {len(m['frames'])}")
    try:
        from compression import zstd  # Python 3.14+
    except ImportError:
        pass
    else:
        if zstd.decompress(data) != out:
            probs.append("compression.zstd disagrees")
    return out, probs


# ================================================================ dispatch

CONTAINERS = {"zip": (read_zip, False), "tar": (read_tar, True), "cpio": (read_cpio, True), "7z": (read_7z, True)}
STREAMS = {"gzip": read_gzip, "bzip2": read_bzip2, "xz": read_xz, "lzma": read_lzma,
           "compress": read_compress, "zstd": read_zstd}


def verify_bytes(m: Dict, data: bytes) -> List[str]:
    probs: List[str] = []
    if m.get("byte_exact") and m.get("file"):
        if len(data) != m["bytes"] or sha(data) != m["sha256"]:
            probs.append("file bytes differ from the manifest (sha256)")
    try:
        if m["format"] in CONTAINERS:
            reader, strip = CONTAINERS[m["format"]]
            got, probs2 = reader(data, m)
            probs += probs2
            if m["format"] == "zip":
                probs += check_zip_times(got, m["entries"])
            probs += compare(got, m["entries"], strip, PRESENCE_KEYS.get(m["format"], frozenset()))
            probs += check_nested(got, m["entries"])
        else:
            plain, probs2 = STREAMS[m["format"]](data, m)
            probs += probs2
            if len(plain) != m["decompressed_bytes"] or sha(plain) != m["decompressed_sha256"]:
                probs.append(f"decompressed to {len(plain)} bytes with a different sha256")
            elif "payload" in m:
                probs += [f"payload: {p}" for p in verify_bytes(m["payload"], plain)]
    except Exception as e:  # a reader crash is a finding
        probs.append(f"could not read ({type(e).__name__}: {e})")
    return probs


def main() -> int:
    ok = True
    order = ["zip", "tar", "cpio", "7z", "gzip", "bzip2", "xz", "lzma", "compress", "zstd"]
    groups: Dict[str, List[Dict]] = {}
    for m in MAN["archives"]:
        groups.setdefault(m["format"], []).append(m)
    seen = set()
    for fmt in order:
        probs = []
        for m in groups.get(fmt, []):
            seen.add(m["id"])
            with open(os.path.join(F, *m["file"].split("/")), "rb") as f:
                probs += [f"{m['id']}: {p}" for p in verify_bytes(m, f.read())]
        n = len(groups.get(fmt, []))
        if probs:
            ok = False
            print(f"BAD {fmt:9} {n} archives")
            for p in probs:
                print(f"    {p}")
        else:
            print(f"OK  {fmt:9} {n} archives")
    on_disk = {os.path.relpath(os.path.join(d, f), F).replace(os.sep, "/")
               for d, _s, fs in os.walk(F) for f in fs}
    listed = {m["file"] for m in MAN["archives"]}
    if on_disk != listed or len(seen) != MAN["archive_count"]:
        ok = False
        print(f"BAD files   on disk but not in the manifest: {sorted(on_disk - listed)}; "
              f"missing: {sorted(listed - on_disk)}")
    print("ALL OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
