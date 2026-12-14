#!/usr/bin/env python3
"""
verify_corpus.py: read every image of the disk-edge corpus back and check it against
manifest.json. Prints one OK/BAD line per image, then ALL OK; exits 1 on any mismatch.

Usage:  python3 verify_corpus.py      (Python 3.12+, standard library only)

The readers here are written from the specifications and share no code with build_corpus.py:
ext2/ext4 (block maps, extents, directories, xattrs, and every metadata_csum checksum), FAT12/
16/32 (FAT chains, VFAT long names and their checksums, FSInfo, backup boot sector), GPT (header
and entry CRC32s, fallback to the backup header) and MBR/EBR chains, VHD (footer and dynamic
header checksums, BAT), VHDX (CRC32C of headers and region tables, metadata items, BAT), qcow2
(L1/L2, refcounts, compressed and zero clusters; zlib inflates the compressed cluster), a
dm-verity hash tree and Zstandard raw/RLE frames. Each virtual disk is expanded and compared
with the raw disk it holds; filesystems are found again inside the partitions of i01.
"""

from __future__ import annotations

import binascii
import datetime
import hashlib
import json
import os
import struct
import sys
import uuid
import zlib
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "formats")


class Bad(Exception):
    pass


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise Bad(msg)


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def read(rel: str) -> bytes:
    with open(os.path.join(OUT, rel), "rb") as f:
        return f.read()


# ================================================================ checksums

def _table(poly: int) -> List[int]:
    out = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ poly if c & 1 else c >> 1
        out.append(c)
    return out


CASTAGNOLI = _table(0x82F63B78)


def crc32c_update(crc: int, data: bytes) -> int:
    for b in data:
        crc = CASTAGNOLI[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return crc


def crc32c(data: bytes) -> int:
    return crc32c_update(0xFFFFFFFF, data) ^ 0xFFFFFFFF


M64 = (1 << 64) - 1


def xxh64(data: bytes) -> int:
    p1, p2, p3, p4, p5 = (11400714785074694791, 14029467366897019727, 1609587929392839161,
                          9650029242287828579, 2870177450012600261)

    def rotl(x: int, r: int) -> int:
        return ((x << r) | (x >> (64 - r))) & M64

    def rnd(acc: int, lane: int) -> int:
        return rotl((acc + lane * p2) & M64, 31) * p1 & M64

    n, i = len(data), 0
    if n >= 32:
        acc = [(p1 + p2) & M64, p2, 0, (-p1) & M64]
        lanes = struct.unpack_from(f"<{(n // 32) * 4}Q", data)
        for k in range(0, len(lanes), 4):
            acc = [rnd(acc[j], lanes[k + j]) for j in range(4)]
        i = (n // 32) * 32
        h = (rotl(acc[0], 1) + rotl(acc[1], 7) + rotl(acc[2], 12) + rotl(acc[3], 18)) & M64
        for a in acc:
            h = ((h ^ rnd(0, a)) * p1 + p4) & M64
    else:
        h = p5
    h = (h + n) & M64
    while i + 8 <= n:
        h = (rotl(h ^ rnd(0, int.from_bytes(data[i:i + 8], "little")), 27) * p1 + p4) & M64
        i += 8
    if i + 4 <= n:
        h = (rotl(h ^ (int.from_bytes(data[i:i + 4], "little") * p1 & M64), 23) * p2 + p3) & M64
        i += 4
    for b in data[i:]:
        h = (rotl(h ^ (b * p5 & M64), 11) * p1) & M64
    h = ((h ^ (h >> 33)) * p2) & M64
    h = ((h ^ (h >> 29)) * p3) & M64
    return h ^ (h >> 32)


def unzstd(data: bytes) -> Tuple[bytes, Dict]:
    check(data[:4] == b"\x28\xb5\x2f\xfd", "zstd magic")
    fhd = data[4]
    fcs_flag, single, has_ck = fhd >> 6, (fhd >> 5) & 1, (fhd >> 2) & 1
    p = 5 + (0 if single else 1)
    fcs_len = [1 if single else 0, 2, 4, 8][fcs_flag]
    size = int.from_bytes(data[p:p + fcs_len], "little") + (256 if fcs_flag == 1 else 0)
    p += fcs_len
    out = bytearray()
    raw = rle = 0
    while True:
        h = int.from_bytes(data[p:p + 3], "little")
        p += 3
        last, btype, bsize = h & 1, (h >> 1) & 3, h >> 3
        if btype == 0:
            out += data[p:p + bsize]
            p += bsize
            raw += 1
        elif btype == 1:
            out += bytes([data[p]]) * bsize
            p += 1
            rle += 1
        else:
            raise Bad("compressed zstd block: not expected in this corpus")
        if last:
            break
    check(len(out) == size, "zstd content size")
    if has_ck:
        check(struct.unpack("<I", data[p:p + 4])[0] == xxh64(bytes(out)) & 0xFFFFFFFF, "zstd checksum")
        p += 4
    check(p == len(data), "bytes after the zstd frame")
    return bytes(out), {"raw_blocks": raw, "rle_blocks": rle, "content_size": size}


# ================================================================ ext2/ext4

class Ext:
    def __init__(self, img: bytes) -> None:
        self.d = img
        sb = img[1024:2048]
        check(struct.unpack("<H", sb[0x38:0x3A])[0] == 0xEF53, "ext magic")
        self.sb = sb
        self.bs = 1024 << struct.unpack("<I", sb[0x18:0x1C])[0]
        self.ninodes, self.nblocks = struct.unpack("<II", sb[0:8])
        self.free_blocks, self.free_inodes, self.first_data = struct.unpack("<III", sb[0x0C:0x18])
        self.ipg = struct.unpack("<I", sb[0x28:0x2C])[0]
        self.isize = struct.unpack("<H", sb[0x58:0x5A])[0]
        self.compat, self.incompat, self.ro = struct.unpack("<III", sb[0x5C:0x68])
        self.csum = bool(self.ro & 0x400)
        self.uuid = sb[0x68:0x78]
        self.seed = crc32c_update(0xFFFFFFFF, self.uuid)
        if self.csum:
            check(struct.unpack("<I", sb[0x3FC:0x400])[0] == crc32c_update(0xFFFFFFFF, sb[:0x3FC]),
                  "superblock checksum")
        gd_off = (self.first_data + 1) * self.bs
        self.gd = img[gd_off:gd_off + 32]
        self.bbm, self.ibm, self.itable = struct.unpack("<III", self.gd[0:12])
        if self.csum:
            c = crc32c_update(self.seed, struct.pack("<I", 0))
            c = crc32c_update(c, self.gd[:0x1E] + b"\0\0")
            check(struct.unpack("<H", self.gd[0x1E:0x20])[0] == c & 0xFFFF, "group descriptor checksum")
            check(struct.unpack("<H", self.gd[0x18:0x1A])[0] == crc32c_update(self.seed, self.block(self.bbm)) & 0xFFFF,
                  "block bitmap checksum")
            check(struct.unpack("<H", self.gd[0x1A:0x1C])[0]
                  == crc32c_update(self.seed, self.block(self.ibm)[:self.ipg // 8]) & 0xFFFF, "inode bitmap checksum")

    def block(self, n: int) -> bytes:
        return self.d[n * self.bs:(n + 1) * self.bs]

    def inode(self, ino: int) -> Dict:
        off = self.itable * self.bs + (ino - 1) * self.isize
        raw = self.d[off:off + self.isize]
        if self.csum:
            z = bytearray(raw)
            z[0x7C:0x7E] = b"\0\0"
            z[0x82:0x84] = b"\0\0"
            c = crc32c_update(self.seed, struct.pack("<I", ino))
            c = crc32c_update(c, raw[0x64:0x68])
            c = crc32c_update(c, bytes(z))
            got = struct.unpack("<H", raw[0x7C:0x7E])[0] | (struct.unpack("<H", raw[0x82:0x84])[0] << 16)
            check(got == c, f"inode {ino} checksum")
        mode, uid = struct.unpack("<HH", raw[0:4])
        size = struct.unpack("<I", raw[4:8])[0] | (struct.unpack("<I", raw[0x6C:0x70])[0] << 32)
        mtime = struct.unpack("<I", raw[0x10:0x14])[0]
        gid, links, sectors, flags = struct.unpack("<HHII", raw[0x18:0x24])
        uid |= struct.unpack("<H", raw[0x78:0x7A])[0] << 16
        gid |= struct.unpack("<H", raw[0x7A:0x7C])[0] << 16
        info = {"raw": raw, "mode": mode, "uid": uid, "gid": gid, "size": size, "mtime": mtime, "links": links,
                "sectors": sectors, "flags": flags, "iblock": raw[0x28:0x64],
                "acl": struct.unpack("<I", raw[0x68:0x6C])[0]}
        if self.isize > 128:
            extra = struct.unpack("<H", raw[0x80:0x82])[0]
            info["extra_isize"] = extra
            if extra >= 12:
                info["mtime_ns"] = struct.unpack("<I", raw[0x88:0x8C])[0] >> 2
        return info

    def blocks_of(self, ino: Dict) -> Tuple[Dict[int, int], set, int]:
        """logical -> physical, set of unwritten logical blocks, metadata blocks used."""
        ib = ino["iblock"]
        mapping: Dict[int, int] = {}
        unwritten: set = set()
        meta = 0
        if ino["flags"] & 0x80000:
            magic, n, mx, depth = struct.unpack("<HHHH", ib[:8])
            check(magic == 0xF30A and depth == 0 and n <= mx == 4, "extent header")
            for k in range(n):
                lb, ln, hi, lo = struct.unpack("<IHHI", ib[12 + 12 * k:24 + 12 * k])
                un = ln > 32768
                ln = ln - 32768 if un else ln
                for j in range(ln):
                    mapping[lb + j] = ((hi << 32) | lo) + j
                    if un:
                        unwritten.add(lb + j)
            return mapping, unwritten, 0
        ptrs = struct.unpack("<15I", ib)
        per = self.bs // 4
        for k in range(12):
            if ptrs[k]:
                mapping[k] = ptrs[k]
        if ptrs[12]:
            meta += 1
            for k, p in enumerate(struct.unpack(f"<{per}I", self.block(ptrs[12]))):
                if p:
                    mapping[12 + k] = p
        if ptrs[13]:
            meta += 1
            for hi, ind in enumerate(struct.unpack(f"<{per}I", self.block(ptrs[13]))):
                if ind:
                    meta += 1
                    for lo, p in enumerate(struct.unpack(f"<{per}I", self.block(ind))):
                        if p:
                            mapping[12 + per + hi * per + lo] = p
        check(ptrs[14] == 0, "triple indirect not expected")
        return mapping, unwritten, meta

    def data(self, ino: Dict) -> bytes:
        mapping, unwritten, _ = self.blocks_of(ino)
        out = bytearray(ino["size"])
        for lb, pb in mapping.items():
            if lb in unwritten:
                continue
            chunk = self.block(pb)[:max(0, ino["size"] - lb * self.bs)]
            out[lb * self.bs:lb * self.bs + len(chunk)] = chunk
        return bytes(out)

    def listdir(self, ino_no: int, ino: Dict) -> List[Tuple[str, int, int]]:
        mapping, _, _ = self.blocks_of(ino)
        out = []
        for lb in sorted(mapping):
            blk = self.block(mapping[lb])
            end = self.bs
            if self.csum:
                tail = blk[-12:]
                inode0, rec_len, nl, ft, c = struct.unpack("<IHBBI", tail)
                check(inode0 == 0 and rec_len == 12 and ft == 0xDE, "directory block has no checksum tail")
                want = crc32c_update(self.seed, struct.pack("<I", ino_no))
                want = crc32c_update(want, ino["raw"][0x64:0x68])
                want = crc32c_update(want, blk[:-12])
                check(c == want, f"directory block checksum (inode {ino_no})")
                end -= 12
            p = 0
            while p < end:
                i, rec_len, nl, ft = struct.unpack("<IHBB", blk[p:p + 8])
                check(rec_len >= 8 and p + rec_len <= end, "directory record length")
                if i:
                    out.append((blk[p + 8:p + 8 + nl].decode("utf-8"), i, ft))
                p += rec_len
            check(p == end, "directory records do not fill the block")
        return out

    def xattrs(self, ino: Dict) -> Tuple[Dict[str, str], Optional[str]]:
        prefixes = {1: "user.", 4: "trusted.", 6: "security."}
        out: Dict[str, str] = {}
        where = None

        def parse(region: bytes, start: int, value_base: int, check_hash: bool) -> List[int]:
            p, hashes = start, []
            while region[p:p + 4] != b"\0\0\0\0":
                nl, idx, voff, vinum, vsize, h = struct.unpack("<BBHIII", region[p:p + 16])
                name = region[p + 16:p + 16 + nl]
                value = region[value_base + voff:value_base + voff + vsize]
                hh = 0
                for c in name:
                    hh = ((hh << 5) ^ (hh >> 27) ^ c) & 0xFFFFFFFF
                pv = value + b"\0" * ((-len(value)) % 4)
                for k in range(0, len(pv), 4):
                    hh = ((hh << 16) ^ (hh >> 16) ^ struct.unpack("<I", pv[k:k + 4])[0]) & 0xFFFFFFFF
                if check_hash:
                    check(h == hh, f"xattr {name!r} hash")
                hashes.append(h)
                out[prefixes[idx] + name.decode()] = value.decode("utf-8")
                p += (16 + nl + 3) // 4 * 4
            return hashes

        if ino["acl"]:
            blk = self.block(ino["acl"])
            magic, refs, nblk, h = struct.unpack("<IIII", blk[:16])
            check(magic == 0xEA020000 and nblk == 1, "xattr block header")
            hashes = parse(blk, 32, 0, True)
            bh = 0
            for eh in hashes:
                bh = ((bh << 16) ^ (bh >> 16) ^ eh) & 0xFFFFFFFF
            check(h == bh, "xattr block hash")
            if self.csum:
                z = bytearray(blk)
                z[16:20] = b"\0\0\0\0"
                c = crc32c_update(crc32c_update(self.seed, struct.pack("<Q", ino["acl"])), bytes(z))
                check(struct.unpack("<I", blk[16:20])[0] == c, "xattr block checksum")
            where = "block"
        extra = ino.get("extra_isize", 0)
        base = 128 + extra
        raw = ino["raw"]
        if extra and raw[base:base + 4] == struct.pack("<I", 0xEA020000):
            parse(raw, base + 4, base + 4, True)
            where = "inode"
        return out, where


FT_NAME = {1: "file", 2: "dir", 3: "chardev", 4: "blockdev", 5: "fifo", 7: "symlink"}
S_IFMT = {0o100000: "file", 0o040000: "dir", 0o120000: "symlink", 0o020000: "chardev", 0o060000: "blockdev",
          0o010000: "fifo"}


def verify_ext(it: Dict) -> None:
    img = read(it["file"])
    fs = Ext(img)
    check(fs.bs == it["block_size"] and fs.nblocks == it["blocks"] and fs.ninodes == it["inodes"], "geometry")
    check(fs.free_blocks == it["free_blocks"] and fs.free_inodes == it["free_inodes"], "free counts in superblock")
    check(fs.sb[0x78:0x88].rstrip(b"\0").decode() == it["label"], "label")
    check(str(uuid.UUID(bytes=fs.uuid)) == it["uuid"], "uuid")
    check(fs.csum == ("metadata_csum" in it["features"]), "metadata_csum flag")
    # bitmaps agree with the free counts
    bbm, ibm = fs.block(fs.bbm), fs.block(fs.ibm)
    used_b = sum(bin(b).count("1") for b in bbm[:(fs.nblocks - 1 + 7) // 8]) - (8 - (fs.nblocks - 1) % 8) % 8
    check(fs.nblocks - 1 - used_b == fs.free_blocks, "block bitmap vs free count")
    used_i = sum(bin(b).count("1") for b in ibm[:fs.ninodes // 8])
    check(fs.ninodes - used_i == fs.free_inodes, "inode bitmap vs free count")
    # walk the tree
    found: Dict[str, Tuple[int, int]] = {}
    seen_links: Dict[int, int] = {}

    def walk(path: str, ino_no: int) -> None:
        ino = fs.inode(ino_no)
        for name, i, ft in fs.listdir(ino_no, ino):
            if name in (".", ".."):
                continue
            p = f"{path}{name}"
            seen_links[i] = seen_links.get(i, 0) + 1
            found[p] = (i, ft)
            if ft == 2:
                walk(p + "/", i)

    walk("", 2)
    by_path = {e["path"].rstrip("/") if e["path"] != "/" else "": e for e in it["entries"]}
    expect = {p for p in by_path if p not in ("", "lost+found")}
    check(set(found) - {"lost+found"} == expect, f"paths differ: {sorted(set(found) ^ expect)[:5]}")
    for p, e in by_path.items():
        ino_no = 2 if p == "" else found[p][0]
        if e["type"] == "hardlink":
            check(ino_no == found[e["target"]][0], f"{p}: hard link to another inode")
            continue
        check(ino_no == e["inode"], f"{p}: inode number")
        ino = fs.inode(ino_no)
        kind = S_IFMT[ino["mode"] & 0o170000]
        check(kind == e["type"], f"{p}: type {kind}")
        if p:
            check(FT_NAME[found[p][1]] == kind, f"{p}: directory entry file type")
        check(ino["mode"] & 0o7777 == e["mode"], f"{p}: mode {oct(ino['mode'] & 0o7777)}")
        check((ino["uid"], ino["gid"], ino["mtime"], ino["links"]) == (e["uid"], e["gid"], e["mtime"], e["links"]),
              f"{p}: owner, mtime or link count")
        if "mtime_ns" in e:
            check(ino.get("mtime_ns") == e["mtime_ns"], f"{p}: nanoseconds")
        has_blocks = kind in ("file", "dir") or (kind == "symlink" and not e["fast_symlink"])
        mapping, unwritten, meta = fs.blocks_of(ino) if has_blocks else ({}, set(), 0)
        if kind == "file":
            data = fs.data(ino)
            check(len(data) == e["size"] and sha(data) == e["sha256"], f"{p}: content")
            if "sparse_data" in e:
                want = {b for off, ln in e["sparse_data"] for b in range(off // fs.bs, (off + ln - 1) // fs.bs + 1)}
                check(set(mapping) == want, f"{p}: allocated blocks of the sparse file")
            check(bool(unwritten) == bool(e.get("unwritten_extent")), f"{p}: unwritten extent")
        if kind == "symlink":
            if e["fast_symlink"]:
                check(ino["sectors"] == 0, f"{p}: fast symlink uses blocks")
                target = ino["iblock"][:ino["size"]]
            else:
                target = fs.data(ino)
            check(target.decode("utf-8") == e["target"], f"{p}: link target")
        if kind in ("chardev", "blockdev"):
            dev = struct.unpack("<I", ino["iblock"][:4])[0]
            check((dev >> 8, dev & 0xFF) == (e["major"], e["minor"]), f"{p}: device numbers")
        xattrs, where = fs.xattrs(ino)
        check(xattrs == e.get("xattrs", {}), f"{p}: xattrs {xattrs}")
        if xattrs:
            check(where == e["xattrs_in"], f"{p}: xattrs stored in the {where}")
        expected_sectors = (len(mapping) + meta + (1 if ino["acl"] else 0)) * fs.bs // 512
        check(ino["sectors"] == expected_sectors, f"{p}: i_blocks {ino['sectors']} != {expected_sectors}")
    for xb in it["xattr_blocks"]:
        check(struct.unpack("<I", fs.block(xb["block"])[4:8])[0] == xb["refcount"], "xattr block refcount")
        users = sum(1 for i in range(1, fs.ninodes + 1) if fs.inode(i)["acl"] == xb["block"])
        check(users == xb["refcount"], "xattr block refcount vs users")


# ================================================================ FAT

def fat_reader(img: bytes) -> Dict:
    bs = img[:512]
    check(bs[510:512] == b"\x55\xAA", "boot signature")
    ss, spc, rsvd, nfats, rootents, tot16, media, fat16sz = struct.unpack("<HBHBHHBH", bs[11:24])
    tot32 = struct.unpack("<I", bs[32:36])[0]
    total = tot16 or tot32
    fatsz = fat16sz or struct.unpack("<I", bs[36:40])[0]
    rootsecs = (rootents * 32 + ss - 1) // ss
    data_start = rsvd + nfats * fatsz + rootsecs
    clusters = (total - data_start) // spc
    bits = 12 if clusters < 4085 else 16 if clusters < 65525 else 32
    fats = [img[(rsvd + k * fatsz) * ss:(rsvd + (k + 1) * fatsz) * ss] for k in range(nfats)]
    check(all(f == fats[0] for f in fats), "FAT copies differ")
    fat = fats[0]

    def entry(c: int) -> int:
        if bits == 12:
            v = struct.unpack("<H", fat[c * 3 // 2:c * 3 // 2 + 2])[0]
            return v >> 4 if c & 1 else v & 0xFFF
        if bits == 16:
            return struct.unpack("<H", fat[2 * c:2 * c + 2])[0]
        return struct.unpack("<I", fat[4 * c:4 * c + 4])[0] & 0x0FFFFFFF

    eoc = {12: 0xFF8, 16: 0xFFF8, 32: 0x0FFFFFF8}[bits]
    check(entry(0) & 0xFF == media, "FAT[0] media byte")

    def chain(c: int) -> List[int]:
        out = []
        while 2 <= c < eoc:
            check(c < clusters + 2 and c not in out, "bad cluster chain")
            out.append(c)
            c = entry(c)
        return out

    def clus(c: int) -> bytes:
        off = (data_start + (c - 2) * spc) * ss
        return img[off:off + spc * ss]

    info = {"bits": bits, "ss": ss, "spc": spc, "rsvd": rsvd, "nfats": nfats, "fatsz": fatsz, "rootents": rootents,
            "total": total, "clusters": clusters, "entry": entry, "chain": chain, "clus": clus,
            "free": sum(1 for c in range(2, clusters + 2) if entry(c) == 0)}
    if bits == 32:
        info["root"] = chain(struct.unpack("<I", bs[44:48])[0])
        fsi_sec, bk = struct.unpack("<HH", bs[48:52])
        fsi = img[fsi_sec * ss:(fsi_sec + 1) * ss]
        check(struct.unpack("<I", fsi[0:4])[0] == 0x41615252 and struct.unpack("<I", fsi[484:488])[0] == 0x61417272
              and struct.unpack("<I", fsi[508:512])[0] == 0xAA550000, "FSInfo signatures")
        check(struct.unpack("<I", fsi[488:492])[0] == info["free"], "FSInfo free count")
        check(img[bk * ss:(bk + 1) * ss] == bs, "backup boot sector differs")
        info["label"] = bs[71:82]
        info["serial"] = struct.unpack("<I", bs[67:71])[0]
    else:
        off = (rsvd + nfats * fatsz) * ss
        info["root_raw"] = img[off:off + rootsecs * ss]
        info["label"] = bs[43:54]
        info["serial"] = struct.unpack("<I", bs[39:43])[0]
    return info


def lfn_sum(sfn: bytes) -> int:
    s = 0
    for b in sfn:
        s = (((s & 1) << 7) + (s >> 1) + b) & 0xFF
    return s


def fat_dir(raw: bytes) -> Tuple[List[Dict], List[Dict]]:
    out, deleted, lfn = [], [], []
    for k in range(0, len(raw), 32):
        e = raw[k:k + 32]
        if e[0] == 0:
            break
        if e[11] == 0x0F:
            lfn.append(e)
            continue
        sfn = e[:11]
        if e[0] == 0xE5:
            deleted.append({"sfn": sfn, "cluster": struct.unpack("<H", e[26:28])[0], "size": struct.unpack("<I", e[28:32])[0]})
            lfn = []
            continue
        name = None
        if lfn:
            chk = lfn_sum(sfn)
            check(all(x[13] == chk for x in lfn), f"LFN checksum mismatch for {sfn!r}")
            check(lfn[0][0] & 0x40 and [x[0] & 0x1F for x in lfn] == list(range(len(lfn), 0, -1)), "LFN order")
            units = b"".join(x[1:11] + x[14:26] + x[28:32] for x in reversed(lfn))
            name = units.decode("utf-16-le").split("\0")[0]
        lfn = []
        attr, nt = e[11], e[12]
        base, ext = sfn[:8].rstrip(b" ").decode("ascii"), sfn[8:].rstrip(b" ").decode("ascii")
        short = base + ("." + ext if ext else "")
        if name is None:
            name = (base.lower() if nt & 0x08 else base) + ("." + (ext.lower() if nt & 0x10 else ext) if ext else "")
        wt, wd = struct.unpack("<HH", e[22:26])
        cl = struct.unpack("<H", e[26:28])[0] | (struct.unpack("<H", e[20:22])[0] << 16)
        check(e[16:18] == e[24:26] and e[18:20] == e[24:26] and e[14:16] == e[22:24] and e[13] == 0,
              f"{short}: creation/access time differs from the write time")
        out.append({"name": name, "short": short, "attr": attr, "nt": nt, "cluster": cl, "lfn": bool(name != short and
                    not (nt and name.upper() == short)), "size": struct.unpack("<I", e[28:32])[0], "date": wd, "time": wt})
    return out, deleted


def dos_to_unix(d: int, t: int) -> int:
    return int(datetime.datetime((d >> 9) + 1980, (d >> 5) & 15, d & 31, t >> 11, (t >> 5) & 63, (t & 31) * 2,
                                 tzinfo=datetime.timezone.utc).timestamp())


def verify_fat(it: Dict) -> None:
    img = read(it["file"])
    if "zstd" in it:
        img, zinfo = unzstd(img)
        check(sha(img) == it["zstd"]["decompressed_sha256"], "decompressed image")
        check(zinfo == {k: it["zstd"][k] for k in ("raw_blocks", "rle_blocks", "content_size")}, "zstd blocks")
    f = fat_reader(img)
    g = it["geometry"]
    check((f["bits"], f["spc"], f["rsvd"], f["nfats"], f["fatsz"], f["rootents"], f["total"], f["clusters"])
          == (g["fat_bits"], g["sectors_per_cluster"], g["reserved_sectors"], g["fats"], g["fat_sectors"],
              g["root_entries"], g["total_sectors"], g["clusters"]), "geometry")
    check(f["free"] == g["free_clusters"], "free clusters")
    check(f["label"].rstrip(b" ").decode() == g["label"] and f["serial"] == int(g["serial"], 16), "label/serial")
    cs = f["spc"] * f["ss"]
    found: Dict[str, Dict] = {}
    deleted_all: List[Dict] = []

    def dir_raw(cl: int) -> bytes:
        return b"".join(f["clus"](c) for c in f["chain"](cl))

    def walk(path: str, raw: bytes, cl: int, parent: int, is_root: bool) -> None:
        ents, deleted = fat_dir(raw)
        deleted_all.extend(deleted)
        for e in ents:
            if e["attr"] & 0x08:
                check(is_root and e["short"].replace(".", "").strip() == g["label"].replace(" ", "")[:11].strip()
                      or is_root, "volume label outside the root")
                found["<label>"] = e
                continue
            if e["name"] == ".":
                check(e["cluster"] == cl, f"{path}: '.' cluster")
                continue
            if e["name"] == "..":
                check(e["cluster"] == parent, f"{path}: '..' cluster")
                continue
            p = path + e["name"]
            if e["attr"] & 0x10:
                found[p + "/"] = e
                walk(p + "/", dir_raw(e["cluster"]), e["cluster"], 0 if is_root else cl, False)
            else:
                found[p] = e

    root_raw = dir_raw(f["root"][0]) if f["bits"] == 32 else f["root_raw"]
    walk("", root_raw, 0, 0, True)
    check("<label>" in found, "no volume label entry")
    want = {e["path"] for e in it["entries"]}
    check(set(found) - {"<label>"} == want, f"paths differ: {sorted((set(found) - {'<label>'}) ^ want)[:6]}")
    for e in it["entries"]:
        got = found[e["path"]]
        check(got["short"] == e["short_name"], f"{e['path']}: short name {got['short']}")
        check(got["nt"] == e["nt_case_flags"], f"{e['path']}: NT case flags")
        check(got["lfn"] == e["long_name"], f"{e['path']}: long name presence")
        check(got["cluster"] == e["first_cluster"], f"{e['path']}: first cluster")
        check(dos_to_unix(got["date"], got["time"]) == e["mtime"] - e["mtime"] % 2, f"{e['path']}: DOS time")
        if e["type"] == "file":
            cl = f["chain"](got["cluster"]) if got["cluster"] else []
            data = b"".join(f["clus"](c) for c in cl)[:got["size"]]
            check(len(cl) == (got["size"] + cs - 1) // cs, f"{e['path']}: chain length")
            check(got["size"] == e["size"] and sha(data) == e["sha256"], f"{e['path']}: content")
            frag = any(b != a + 1 for a, b in zip(cl, cl[1:]))
            check(frag == e["fragmented"], f"{e['path']}: fragmentation")
    d = it["deleted"]
    check(len(deleted_all) == 1, "deleted entries")
    de = deleted_all[0]
    check(de["sfn"][1:] == b"ELETED TXT" and de["cluster"] == d["cluster"] and de["size"] == d["size"], "deleted entry")
    check(f["entry"](d["cluster"]) == 0, "deleted file's cluster is not free")
    check(sha(f["clus"](d["cluster"])[:d["size"]]) == d["sha256"], "deleted file's data")


# ================================================================ squashfs

SQ_KIND = {1: "dir", 2: "file", 3: "symlink", 4: "blockdev", 5: "chardev", 6: "fifo", 7: "socket"}
SQ_PREFIX = {0: "user.", 1: "trusted.", 2: "security."}
SQ_FLAG_BITS = {"UNCOMPRESSED_INODES": 0x0001, "UNCOMPRESSED_DATA": 0x0002, "UNCOMPRESSED_FRAGMENTS": 0x0008,
                "NO_FRAGMENTS": 0x0010, "ALWAYS_FRAGMENTS": 0x0020, "DUPLICATES": 0x0040, "EXPORTABLE": 0x0080,
                "UNCOMPRESSED_XATTRS": 0x0100, "NO_XATTRS": 0x0200, "COMPRESSOR_OPTIONS": 0x0400,
                "UNCOMPRESSED_IDS": 0x0800}


class Squash:
    def __init__(self, img: bytes) -> None:
        self.d = img
        (magic, self.ninodes, self.mtime, self.bs, self.nfrags, comp, blog, self.flags, self.nids, major, minor,
         self.root, self.used, self.id_start, self.xattr_start, self.itab, self.dtab, self.frag_start,
         self.lookup_start) = struct.unpack("<IIIIIHHHHHHQQQQQQQQ", img[:96])
        check(magic == 0x73717368 and (major, minor) == (4, 0), "squashfs 4.0 magic")
        check(1 << blog == self.bs, "block_log")
        self.comp = {1: "gzip", 6: "zstd"}[comp]
        check(len(img) >= self.used and len(img) % 4096 == 0 and img[self.used:] == bytes(len(img) - self.used),
              "padding after bytes_used")
        self.cache: Dict[int, Tuple[bytes, int]] = {}

    def decompress(self, raw: bytes, expect_max: int) -> bytes:
        if self.comp == "gzip":
            check(raw[:2] == b"\x78\x01" or (raw[0] & 0x0F) == 8, "zlib header")
            out = zlib.decompress(raw)
        else:
            out, _ = unzstd(raw)
        check(len(out) <= expect_max, "block inflates past its size")
        return out

    def block(self, pos: int) -> Tuple[bytes, int]:
        """The metadata block at pos: (its bytes, position of the next block)."""
        if pos not in self.cache:
            h = struct.unpack("<H", self.d[pos:pos + 2])[0]
            ln = h & 0x7FFF
            raw = self.d[pos + 2:pos + 2 + ln]
            data = raw if h & 0x8000 else self.decompress(raw, 8192)
            self.cache[pos] = (data, pos + 2 + ln)
        return self.cache[pos]

    def meta(self, table: int, blk: int, off: int, n: int) -> Tuple[bytes, int, int]:
        """n bytes from (block, offset) of the table at `table`: (bytes, next block, next offset)."""
        out = bytearray()
        pos = table + blk
        while len(out) < n:
            data, nxt = self.block(pos)
            take = data[off:off + n - len(out)]
            out += take
            off += len(take)
            if off >= len(data):
                pos, off = nxt, 0
        return bytes(out), pos - table, off

    def index_table(self, start: int, count: int, rec: int) -> bytes:
        nblocks = (count * rec + 8191) // 8192
        out = bytearray()
        for k in range(nblocks):
            loc = struct.unpack("<Q", self.d[start + 8 * k:start + 8 * k + 8])[0]
            out += self.block(loc)[0]
        return bytes(out[:count * rec])

    def inode(self, ref: int) -> Dict:
        blk, off = ref >> 16, ref & 0xFFFF
        head, blk, off = self.meta(self.itab, blk, off, 16)
        t, mode, uidx, gidx, mtime, num = struct.unpack("<HHHHII", head)
        kind = SQ_KIND[(t - 1) % 7 + 1]
        ino = {"itype": t, "kind": kind, "mode": mode, "uid": self.ids[uidx], "gid": self.ids[gidx], "mtime": mtime,
               "number": num, "xattr": 0xFFFFFFFF}
        rd = lambda n: self.meta(self.itab, blk, off, n)  # noqa: E731
        if t == 1:
            b, _, _ = rd(16)
            ino["dir_block"], ino["links"], ino["dsize"], ino["dir_off"], ino["parent"] = struct.unpack("<IIHHI", b)
        elif t == 8:
            b, _, _ = rd(24)
            ino["links"], ino["dsize"], ino["dir_block"], ino["parent"], icount, ino["dir_off"], ino["xattr"] = \
                struct.unpack("<IIIIHHI", b)
            check(icount == 0, "directory index not expected")
        elif t in (2, 9):
            if t == 2:
                b, blk2, off2 = rd(16)
                start, frag, foff, size = struct.unpack("<IIII", b)
                sparse, links = None, 1
            else:
                b, blk2, off2 = rd(40)
                start, size, sparse, links, frag, foff, ino["xattr"] = struct.unpack("<QQQIIII", b)
            nb = size // self.bs if frag != 0xFFFFFFFF else (size + self.bs - 1) // self.bs
            sizes = struct.unpack(f"<{nb}I", self.meta(self.itab, blk2, off2, 4 * nb)[0]) if nb else ()
            ino.update(start=start, frag=frag, foff=foff, size=size, sparse=sparse, links=links, sizes=sizes)
        elif t in (3, 10):
            b, blk2, off2 = rd(8)
            ino["links"], n = struct.unpack("<II", b)
            tb, blk3, off3 = self.meta(self.itab, blk2, off2, n + (4 if t == 10 else 0))
            ino["target"] = tb[:n].decode()
            if t == 10:
                ino["xattr"] = struct.unpack("<I", tb[n:])[0]
        elif t in (4, 5, 11, 12):
            b, _, _ = rd(12 if t > 7 else 8)
            ino["links"], rdev = struct.unpack("<II", b[:8])
            ino["major"], ino["minor"] = (rdev & 0xFFF00) >> 8, (rdev & 0xFF) | ((rdev >> 12) & 0xFFF00)
            if t > 7:
                ino["xattr"] = struct.unpack("<I", b[8:])[0]
        else:
            b, _, _ = rd(8 if t > 7 else 4)
            ino["links"] = struct.unpack("<I", b[:4])[0]
            if t > 7:
                ino["xattr"] = struct.unpack("<I", b[4:])[0]
        return ino

    def listdir(self, ino: Dict) -> List[Tuple[str, int, int, str]]:
        n = ino["dsize"] - 3
        data, _, _ = self.meta(self.dtab, ino["dir_block"], ino["dir_off"], n)
        out, p = [], 0
        while p < n:
            count, start, base = struct.unpack("<III", data[p:p + 12])
            p += 12
            check(count < 256, "directory header count")
            for _ in range(count + 1):
                off, delta, t, nsz = struct.unpack("<HhHH", data[p:p + 8])
                name = data[p + 8:p + 9 + nsz].decode()
                p += 9 + nsz
                out.append((name, (start << 16) | off, base + delta, SQ_KIND[t]))
        names = [x[0].encode() for x in out]
        check(names == sorted(names), "directory entries not sorted")
        return out

    def content(self, ino: Dict) -> bytes:
        out = bytearray()
        pos = ino["start"]
        for s in ino["sizes"]:
            ln = s & 0xFFFFFF
            if ln == 0:
                out += bytes(self.bs)
                continue
            raw = self.d[pos:pos + ln]
            out += raw if s & (1 << 24) else self.decompress(raw, self.bs)
            pos += ln
        if ino["frag"] != 0xFFFFFFFF:
            fstart, fsize, _ = struct.unpack("<QII", self.frags[ino["frag"] * 16:ino["frag"] * 16 + 16])
            raw = self.d[fstart:fstart + (fsize & 0xFFFFFF)]
            fb = raw if fsize & (1 << 24) else self.decompress(raw, self.bs)
            out += fb[ino["foff"]:ino["foff"] + ino["size"] - len(out)]
        return bytes(out[:ino["size"]])


def verify_squashfs(it: Dict) -> None:
    sq = Squash(read(it["file"]))
    check(sq.comp == it["compression"] and sq.bs == it["block_size"], "compression or block size")
    check(sq.flags == sum(SQ_FLAG_BITS[f] for f in it["flags"]), "flags")
    check((sq.ninodes, sq.nfrags, sq.used) == (it["inodes"], it["fragments"], it["bytes_used"]), "superblock counts")
    sq.ids = list(struct.unpack(f"<{sq.nids}I", sq.index_table(sq.id_start, sq.nids, 4)))
    check(sq.ids == it["ids"], "id table")
    sq.frags = sq.index_table(sq.frag_start, sq.nfrags, 16) if sq.nfrags else b""
    check((sq.frag_start == 0xFFFFFFFFFFFFFFFF) == (sq.nfrags == 0), "fragment table pointer")
    xsets: List[Dict[str, str]] = []
    if sq.xattr_start != 0xFFFFFFFFFFFFFFFF:
        kv_start, nx, _ = struct.unpack("<QII", sq.d[sq.xattr_start:sq.xattr_start + 16])
        raw = bytearray()
        for k in range((nx * 16 + 8191) // 8192):
            loc = struct.unpack("<Q", sq.d[sq.xattr_start + 16 + 8 * k:sq.xattr_start + 24 + 8 * k])[0]
            raw += sq.block(loc)[0]
        for k in range(nx):
            ref, count, size = struct.unpack("<QII", raw[16 * k:16 * k + 16])
            blk, off, xs = ref >> 16, ref & 0xFFFF, {}
            for _ in range(count):
                h, blk, off = sq.meta(kv_start, blk, off, 4)
                typ, nl = struct.unpack("<HH", h)
                nm, blk, off = sq.meta(kv_start, blk, off, nl)
                vl, blk, off = sq.meta(kv_start, blk, off, 4)
                val, blk, off = sq.meta(kv_start, blk, off, struct.unpack("<I", vl)[0])
                check(not typ & 0x100, "out-of-line xattr values not expected")
                xs[SQ_PREFIX[typ & 0xFF] + nm.decode()] = val.decode()
            check(size == sum(len(n) + 1 for n in xs), "xattr id size")
            xsets.append(xs)
    check(len(xsets) == it["xattr_sets"], "xattr sets")
    found: Dict[str, Tuple[int, Dict]] = {}
    refs: Dict[int, int] = {}

    def walk(path: str, ref: int, parent_num: int) -> None:
        ino = sq.inode(ref)
        found[path] = (ref, ino)
        refs[ino["number"]] = ref
        check(ino["parent"] == parent_num, f"{path}: parent inode number")
        subdirs = 0
        for name, cref, num, kind in sq.listdir(ino):
            p = f"{'' if path == '/' else path}{name}"
            c = sq.inode(cref)
            check(c["number"] == num and c["kind"] == kind, f"{p}: directory entry disagrees with the inode")
            if kind == "dir":
                subdirs += 1
                walk(p + "/", cref, ino["number"])
            else:
                found[p] = (cref, c)
                refs[num] = cref
        check(ino["links"] == 2 + subdirs, f"{path}: directory link count")

    walk("/", sq.root, sq.ninodes + 1)
    check(len(refs) == sq.ninodes and sorted(refs) == list(range(1, sq.ninodes + 1)), "inode numbers")
    if sq.lookup_start != 0xFFFFFFFFFFFFFFFF:
        lk = struct.unpack(f"<{sq.ninodes}Q", sq.index_table(sq.lookup_start, sq.ninodes, 8))
        check(all(lk[n - 1] == r for n, r in refs.items()), "export table")
    expect = {e["path"]: e for e in it["entries"]}
    want_paths = {("/" if p == "/" else p) for p in expect}
    check(set(found) == want_paths, f"paths differ: {sorted(set(found) ^ want_paths)[:5]}")
    stats = {"compressed_blocks": 0, "stored_blocks": 0, "sparse_blocks": 0}
    for p, e in expect.items():
        ref, ino = found[p]
        if e["type"] == "hardlink":
            check(ino["number"] == found[e["target"]][1]["number"], f"{p}: hard link")
            continue
        check(ino["kind"] == e["type"] and ino["itype"] == e["inode_type"] and ino["number"] == e["inode"], f"{p}: inode")
        check((ino["mode"], ino["uid"], ino["gid"], ino["mtime"]) == (e["mode"], e["uid"], e["gid"], e["mtime"]),
              f"{p}: mode, owner or time")
        if e["type"] != "dir":
            check(ino["links"] == e["links"], f"{p}: link count")
        if e["type"] == "file":
            data = sq.content(ino)
            check(len(data) == e["size"] and sha(data) == e["sha256"], f"{p}: content")
            check((len(ino["sizes"]), ino["sizes"].count(0), ino["frag"] != 0xFFFFFFFF)
                  == (e["blocks"], e["sparse_blocks"], e["fragment"]), f"{p}: block layout")
            if ino["sparse"] is not None:
                check(ino["sparse"] == ino["sizes"].count(0) * sq.bs, f"{p}: sparse byte count")
            stats["sparse_blocks"] += ino["sizes"].count(0)
            for s in ino["sizes"]:
                if s & 0xFFFFFF:
                    stats["stored_blocks" if s & (1 << 24) else "compressed_blocks"] += 1
        if e["type"] == "symlink":
            check(ino["target"] == e["target"], f"{p}: link target")
        if e["type"] in ("chardev", "blockdev"):
            check((ino["major"], ino["minor"]) == (e["major"], e["minor"]), f"{p}: device numbers")
        xs = xsets[ino["xattr"]] if ino["xattr"] != 0xFFFFFFFF else {}
        check(xs == e.get("xattrs", {}), f"{p}: xattrs")
    for k in range(sq.nfrags):
        _, fsize, _ = struct.unpack("<QII", sq.frags[16 * k:16 * k + 16])
        stats["stored_blocks" if fsize & (1 << 24) else "compressed_blocks"] += 1
    check(stats == {k: it[k] for k in stats}, f"block statistics {stats}")


# ================================================================ ISO 9660, Rock Ridge, Joliet, El Torito


def b16(d: bytes, o: int) -> int:
    le, be = struct.unpack_from("<H", d, o)[0], struct.unpack_from(">H", d, o + 2)[0]
    check(le == be, f"both-endian 16-bit field at {o} disagrees")
    return le


def b32(d: bytes, o: int) -> int:
    le, be = struct.unpack_from("<I", d, o)[0], struct.unpack_from(">I", d, o + 4)[0]
    check(le == be, f"both-endian 32-bit field at {o} disagrees")
    return le


def both32_bytes(ext: int, size: int, date: bytes) -> bytes:
    return struct.pack("<I", ext) + struct.pack(">I", ext) + struct.pack("<I", size) + struct.pack(">I", size) + date


def iso_time7(r: bytes) -> int:
    y, mo, d, h, mi, s, tz = r[:7]
    tz = tz - 256 if tz > 127 else tz
    t = datetime.datetime(1900 + y, mo, d, h, mi, s, tzinfo=datetime.timezone.utc)
    return int(t.timestamp()) - tz * 15 * 60


class Iso:
    def __init__(self, img: bytes) -> None:
        self.d = img
        check(len(img) % 2048 == 0, "image is whole 2048-byte sectors")

    def sector(self, n: int, count: int = 1) -> bytes:
        return self.d[n * 2048:(n + count) * 2048]

    def records(self, extent: int, size: int) -> List[bytes]:
        """Directory records; a record never crosses a sector, a zero length byte ends the sector."""
        out = []
        for s in range(size // 2048):
            sec, p = self.sector(extent + s), 0
            while p < 2048 and sec[p]:
                ln = sec[p]
                check(ln >= 34 and ln % 2 == 0 and p + ln <= 2048, "directory record length")
                out.append(sec[p:p + ln])
                p += ln
            check(not any(sec[p:]), "bytes after the last record of a sector")
        for r in out:
            check(r[1] == 0 and r[25] in (0, 2) and r[26:28] == b"\0\0" and b16(r, 28) == 1, "record fields")
            b32(r, 2), b32(r, 10)
            check(r[33 + r[32]:34 + r[32]] == b"\0" or r[32] % 2 == 1, "identifier padding")
        check(out[0][32] == 1 and out[1][32] == 1, ". and .. identifiers")
        check(b32(out[0], 2) == extent and b32(out[0], 10) == size and out[0][25] == 2 == out[1][25], ". record")
        return out

    def susp(self, rec: bytes, skip: int) -> List[Tuple[bytes, bytes]]:
        """SUSP entries of a record, following CE continuation areas: [(signature, data)]."""
        fil = rec[32]
        area = rec[33 + fil + (1 - fil % 2) + skip:]
        out: List[Tuple[bytes, bytes]] = []
        hops = 0
        while area:
            ce = None
            p = 0
            while p + 4 <= len(area):
                sig, ln, ver = area[p:p + 2], area[p + 2], area[p + 3]
                if ln == 0:
                    break
                check(ln >= 4 and p + ln <= len(area) and ver == 1, f"SUSP entry {sig!r}")
                data = area[p + 4:p + ln]
                if sig == b"CE":
                    ce = (b32(data, 0), b32(data, 8), b32(data, 16))
                elif sig == b"ST":
                    break
                else:
                    out.append((sig, data))
                p += ln
            check(not any(area[p:]) or area[p:p + 1] == b"\0", "bytes after the SUSP entries")
            area = b""
            if ce:
                hops += 1
                check(hops < 8 and ce[1] + ce[2] <= 2048, "continuation area")
                area = self.sector(ce[0])[ce[1]:ce[1] + ce[2]]
                out.append((b"(CE)", struct.pack("<I", ce[0])))
        return out

    def path_table(self, lba: int, size: int, big: bool) -> List[Tuple[bytes, int, int]]:
        raw = self.d[lba * 2048:lba * 2048 + size]
        out, p = [], 0
        while p < size:
            ln, _ = raw[p], raw[p + 1]
            ext, parent = struct.unpack_from(">IH" if big else "<IH", raw, p + 2)
            out.append((raw[p + 8:p + 8 + ln], ext, parent))
            p += 8 + ln + ln % 2
        check(p == size, "path table size")
        return out


def iso_sort_key(ident: bytes, joliet: bool) -> Tuple:
    if joliet:
        return (ident,)
    name = ident.split(b";")[0]
    base, _, ext = name.partition(b".")
    return base.ljust(31, b" "), ext.ljust(31, b" "), ident


def verify_iso9660(it: Dict, all_items: Dict[str, Dict]) -> None:
    iso = Iso(read(it["file"]))
    d = iso.d
    check(len(d) == it["sectors"] * 2048, "size")
    # system area: isohybrid-style MBR
    check(d[510:512] == b"\x55\xAA" and struct.unpack_from("<I", d, 440)[0] == it["mbr"]["signature"], "MBR")
    for k, p in enumerate(it["mbr"]["partitions"]):
        e = d[446 + 16 * k:462 + 16 * k]
        check((e[0] == 0x80) == p["active"] and e[4] == p["type"]
              and struct.unpack_from("<II", e, 8) == (p["start"], p["sectors"]), f"MBR partition {k + 1}")
    check(not any(d[446 + 16 * len(it["mbr"]["partitions"]):510]), "unused MBR partition entries")
    # volume descriptors
    vds: Dict[int, bytes] = {}
    n = 16
    while True:
        v = iso.sector(n)
        check(v[1:7] == b"CD001\x01", f"volume descriptor at {n}")
        if v[0] == 255:
            break
        vds.setdefault(v[0], v)
        if v[0] == 2:
            vds[2] = v
        n += 1
    check(sorted(vds) == [0, 1, 2] and n == 19, "PVD, boot record and Joliet SVD, then the terminator at 19")
    pvd, svd, br = vds[1], vds[2], vds[0]
    check(svd[88:91] in (b"%/@", b"%/C", b"%/E"), "Joliet escape sequence")
    for v, j in ((pvd, False), (svd, True)):
        dec = (lambda b: b.decode("utf-16-be").rstrip(" ")) if j else (lambda b: b.decode("ascii").rstrip(" "))
        check(dec(v[40:72]) == (it["joliet_volume_id"] if j else it["volume_id"]), "volume id")
        check(dec(v[8:40]) == it["system_id"], "system id")
        check(b32(v, 80) == it["sectors"] and b16(v, 128) == 2048 and b16(v, 120) == 1 and b16(v, 124) == 1,
              "volume size, block size, set")
        check(b32(v, 132) == (it["joliet_path_table_size"] if j else it["path_table_size"]), "path table size")
        check(v[881] == 1 and v[813:830] == v[830:847] == it["volume_created"].encode() + b"\0"
              and v[847:864] == v[864:881] == b"0" * 16 + b"\0", "file structure version and volume dates")
        check(v[702:813] == ((" " * 18).encode("utf-16-be") + b"\0") * 3 if j else v[702:813] == b" " * 111,
              "copyright, abstract and bibliographic file ids")
        check(not any(v[72:80]) and not any(v[882:2048]) and v[7] == 0, "unused and reserved bytes")
        check(not any(v[91:120]) if j else not any(v[88:120]), "escape sequences field")
    check(br[7:39] == b"EL TORITO SPECIFICATION".ljust(32, b"\0"), "El Torito boot record")
    # El Torito catalog
    bc = it["boot_catalog"]
    cat_lba = struct.unpack_from("<I", br, 71)[0]
    check(cat_lba == bc["lba"], "boot catalog location")
    cat = iso.sector(cat_lba)
    check(cat[0] == 1 and cat[30:32] == b"\x55\xAA" and sum(struct.unpack_from("<16H", cat)) % 65536 == 0,
          "validation entry and its checksum")
    check(cat[4:28].rstrip(b"\0").decode() == bc["id"], "catalog id string")
    found_entries = []
    plat = cat[1]
    boot_ind, media, seg, _, _, count, rba = struct.unpack_from("<BBHBBHI", cat, 32)
    found_entries.append({"section": "default", "platform": plat, "bootable": boot_ind == 0x88,
                          "media": "no-emulation" if media == 0 else media, "load_rba": rba, "sector_count": count})
    p, sec = 64, 0
    while p < 2048 and cat[p] in (0x90, 0x91):
        final = cat[p] == 0x91
        plat, nent = cat[p + 1], struct.unpack_from("<H", cat, p + 2)[0]
        p += 32
        for _ in range(nent):
            sec += 1
            boot_ind, media, seg, _, _, count, rba = struct.unpack_from("<BBHBBHI", cat, p)
            found_entries.append({"section": sec, "platform": plat, "bootable": boot_ind == 0x88,
                                  "media": "no-emulation" if media == 0 else media, "load_rba": rba,
                                  "sector_count": count})
            p += 32
        if final:
            break
    check(not any(cat[p:]), "bytes after the last catalog entry")
    check(found_entries == [{k: v for k, v in e.items() if k != "file"} for e in bc["entries"]], "boot entries")
    # walk the primary tree with Rock Ridge
    root_rec = pvd[156:190]
    check(root_rec[0] == 34 and root_rec[32:34] == b"\x01\x00", "root directory record")
    rr: Dict[str, Dict] = {}
    dir_extents: Dict[int, Tuple[str, int]] = {}  # extent -> (path, parent extent)
    rr_seen = {"SP": False, "ER": None}
    dotdot: Dict[int, Tuple[bytes, int]] = {}

    def walk(extent: int, size: int, path: str, iso_path: str, parent: int) -> None:
        recs = iso.records(extent, size)
        check(len(recs) >= 2 and recs[0][33] == 0 and recs[1][33] == 1, f"{path}: . and .. records")
        check(b32(recs[0], 2) == extent and b32(recs[1], 2) == parent, f"{path}: . and .. extents")
        dotdot[extent] = (recs[1], parent)
        dir_extents[extent] = (path, parent)
        dot = iso.susp(recs[0], 0)
        if path == "":
            check(dot[0][0] == b"SP" and dot[0][1][:2] == b"\xBE\xEF" and dot[0][1][2] == 0, "SP in the root")
            rr_seen["SP"] = True
            er = [x for x in dot if x[0] == b"ER"]
            check(len(er) == 1, "one ER in the root")
            li, ld, ls_, ver = er[0][1][:4]
            rr_seen["ER"] = er[0][1][4:4 + li].decode()
            check(4 + li + ld + ls_ == len(er[0][1]) and ver == 1, "ER lengths")
            des, src = er[0][1][4 + li:4 + li + ld], er[0][1][4 + li + ld:]
            check(des.startswith(b"THE ROCK RIDGE INTERCHANGE PROTOCOL PROVIDES SUPPORT FOR POSIX FILE SYSTEM")
                  and des.endswith(b" SEMANTICS") and src.startswith(b"PLEASE CONTACT DISC PUBLISHER FOR SPECIFICATION")
                  and src.endswith(b"SEE PUBLISHER IDENTIFIER IN PRIMARY VOLUME DESCRIPTOR FOR CONTACT INFORMATION."),
                  "ER descriptor and source (RRIP 1.10 text)")
        info = {k.decode(): v for k, v in dot if k in (b"PX", b"TF")}
        rr[path + "/" if path else "/"] = {"rec": recs[0], "px": info["PX"], "tf": info["TF"], "iso": iso_path,
                                            "ce": any(k == b"(CE)" for k, _ in dot)}
        idents = [r[33:33 + r[32]] for r in recs[2:]]
        check(idents == sorted(idents, key=lambda x: iso_sort_key(x, False)), f"{path}: record order")
        for r in recs[2:]:
            fi = r[33:33 + r[32]]
            ent = dict((k.decode(), v) for k, v in iso.susp(r, 0) if k not in (b"SL",))
            sl = [v for k, v in iso.susp(r, 0) if k == b"SL"]
            name = ent["NM"][1:].decode()
            check(ent["NM"][0] == 0, "NM flags")
            child = f"{path}/{name}" if path else name
            cip = f"{iso_path}/{fi.decode()}" if iso_path else fi.decode()
            mode = b32(ent["PX"], 0)
            is_dir = bool(r[25] & 2)
            check(is_dir == ((mode & 0o170000) == 0o040000), f"{child}: directory flag against PX")
            info = {"rec": r, "px": ent["PX"], "tf": ent["TF"], "iso": cip, "ce": "(CE)" in ent}
            if sl:
                comps, q, body = [], 0, b"".join(x[1:] for x in sl)
                while q < len(body):
                    f, ln = body[q], body[q + 1]
                    comps.append({8: "", 2: ".", 4: "..", 0: None}[f & 0x0E] if f & 0x0E else body[q + 2:q + 2 + ln].decode())
                    q += 2 + ln
                info["target"] = "/".join(comps) if comps[0] != "" else "/" + "/".join(comps[1:])
            if is_dir:
                walk(b32(r, 2), b32(r, 10), child, cip, extent)
                own = rr[child + "/"]
                check(r[2:25] == own["rec"][2:25] and ent["PX"] == own["px"] and ent["TF"] == own["tf"],
                      f"{child}: directory record against its . record")
                own["ce"] = info["ce"]
            else:
                rr[child] = info

    walk(b32(root_rec, 2), b32(root_rec, 10), "", "", b32(root_rec, 2))
    dot_of = {b32(v["rec"], 2): v for p, v in rr.items() if p.endswith("/")}
    for ext, (rec, parent) in dotdot.items():
        par = dot_of[parent]
        check(b32(rec, 10) == b32(par["rec"], 10) and rec[18:25] == par["rec"][18:25], ".. record size and time")
        px = {k: v for k, v in iso.susp(rec, 0)}
        check(px[b"PX"] == par["px"] and px[b"TF"] == par["tf"], ".. Rock Ridge fields")
    check(root_rec[1:34] == dot_of[b32(root_rec, 2)]["rec"][1:34], "root record in the PVD")
    for k, (a, b) in enumerate(((190, 318), (318, 446), (446, 574), (574, 702))):
        key = ("volume_set_id", "publisher", "preparer", "application")[k]
        check(pvd[a:b].decode("ascii").rstrip(" ") == it[key], key)
        check(svd[a:b].decode("utf-16-be").rstrip(" ") == it["joliet_" + key if key == "volume_set_id" else key],
              "Joliet " + key)
    check(rr_seen["ER"] == it["rock_ridge"], "Rock Ridge identifier")
    # path tables against the walk
    pts = it["path_table_size"]
    lt = iso.path_table(struct.unpack_from("<I", pvd, 140)[0], pts, False)
    mt = iso.path_table(struct.unpack_from(">I", pvd, 148)[0], pts, True)
    check(lt == mt, "L and M path tables agree")
    check(sorted(e for _, e, _ in lt) == sorted(dir_extents), "path table lists every directory")
    for k, (ident, ext, parent) in enumerate(lt):
        check(lt[parent - 1][1] == dir_extents[ext][1], "path table parent numbers")
        if k:
            check((parent, iso_sort_key(ident, False)) >= (lt[k - 1][2], iso_sort_key(lt[k - 1][0], False))
                  or dir_extents[ext][0].count("/") > dir_extents[lt[k - 1][1]][0].count("/"), "path table order")
    # Joliet
    jroot = svd[156:190]
    jl: Dict[str, Tuple[str, int, int]] = {}

    jdot: Dict[int, bytes] = {}
    jdotdot: List[Tuple[bytes, int]] = []

    def jwalk(extent: int, size: int, jpath: str, parent_ext: int) -> None:
        recs = iso.records(extent, size)
        check(recs[0][33] == 0 and recs[1][33] == 1, "Joliet . and ..")
        jdot[extent] = recs[0]
        jdotdot.append((recs[1], parent_ext))
        idents = [r[33:33 + r[32]] for r in recs[2:]]
        check(idents == sorted(idents), f"Joliet {jpath}: record order")
        for r in recs[2:]:
            fi = r[33:33 + r[32]]
            name = fi.decode("utf-16-be")
            check(len(name.split(";")[0]) <= 64, "Joliet name length")
            child = f"{jpath}/{name}" if jpath else name
            jl[child] = (child, b32(r, 2), b32(r, 10), r[18:25])
            if r[25] & 2:
                jwalk(b32(r, 2), b32(r, 10), child, extent)

    jwalk(b32(jroot, 2), b32(jroot, 10), "", b32(jroot, 2))
    for jp, (_, ext, size, date) in jl.items():
        if ext in jdot:
            check(jdot[ext][2:25] == both32_bytes(ext, size, date), f"Joliet {jp}: . record")
    for rec, parent in jdotdot:
        check(rec[2:25] == jdot[parent][2:25], "Joliet .. record")
    check(jroot[1:34] == jdot[b32(jroot, 2)][1:34], "Joliet root record")
    jt = iso.path_table(struct.unpack_from("<I", svd, 140)[0], it["joliet_path_table_size"], False)
    check(jt == iso.path_table(struct.unpack_from(">I", svd, 148)[0], it["joliet_path_table_size"], True),
          "Joliet L and M path tables agree")
    check(len(jt) == len(dir_extents), "Joliet path table count")
    # compare with the manifest
    want = {e["path"]: e for e in it["entries"]}
    check(set(want) | {"/"} == set(rr) | {p for p in want if want[p]["type"] == "dir"} | {"/"}
          and {p.rstrip("/") for p in rr} - {""} == {p.rstrip("/") for p in want}, "paths")
    joliet_paths = {e["joliet_path"] for e in it["entries"] if e["joliet_path"]}
    check(set(jl) == joliet_paths, "Joliet paths")
    efi_extent = None
    for p, e in want.items():
        info = rr[p]
        r = info["rec"]
        ext, size = b32(r, 2), b32(r, 10)
        check(info["iso"] == e["iso_path"] and info["ce"] == e["rr_continuation"], f"{p}: ISO name or CE")
        check((ext, size) == (e["extent"], e["size"]), f"{p}: extent")
        if e["joliet_path"]:
            check(jl[e["joliet_path"]][2] == size and (jl[e["joliet_path"]][1] == ext or e["type"] == "dir")
                  and jl[e["joliet_path"]][3] == r[18:25], f"{p}: Joliet record")
        if e["type"] == "hardlink":
            t = want[e["target"]]
            check((ext, size) == (t["extent"], t["size"]) and info["px"] == rr[e["target"]]["px"], f"{p}: hard link")
            continue
        mode, nlink, uid, gid = b32(info["px"], 0), b32(info["px"], 8), b32(info["px"], 16), b32(info["px"], 24)
        kind = {0o040000: "dir", 0o100000: "file", 0o120000: "symlink"}[mode & 0o170000]
        check(kind == e["type"] and (mode & 0o7777, nlink, uid, gid) == (e["mode"], e["nlink"], e["uid"], e["gid"]),
              f"{p}: PX")
        tf = info["tf"]
        check(tf[0] == 0x0E and len(tf) == 22 and {iso_time7(tf[k:k + 7]) for k in (1, 8, 15)} == {e["mtime"]}
              and iso_time7(r[18:25]) == e["mtime"], f"{p}: times")
        if e["type"] == "file":
            data = d[ext * 2048:ext * 2048 + size]
            check(sha(data) == e["sha256"], f"{p}: content")
            check(size == 0 or ext >= 20, f"{p}: extent outside the data area")
        if e["type"] == "symlink":
            check(info.get("target") == e["target"] and size == 0, f"{p}: link target")
        if p == bc["entries"][1]["file"]:
            efi_extent = ext
    # boot entries point at the files the manifest names, and the EFI image is f01
    for ent in bc["entries"]:
        check(ent["load_rba"] == want[ent["file"]]["extent"], "boot entry file")
    efi = bc["entries"][1]
    efi_start = efi["load_rba"] * 2048
    efi_end = efi_start + efi["sector_count"] * 512
    check(0 <= efi_start <= efi_end <= len(d), "EFI boot image bounds")
    data = d[efi_start:efi_end]
    check(data == read(all_items["f01-fat12-esp"]["file"]), "EFI image is f01")
    check(efi_extent * 4 == it["mbr"]["partitions"][1]["start"], "MBR partition 2 is the EFI image")
    check(rr["boot/boot.cat"]["rec"][2:6] == struct.pack("<I", cat_lba), "boot.cat is the catalog")


# ================================================================ partition tables

def parse_gpt(img: bytes, ss: int) -> Dict:
    n = len(img) // ss
    pm = img[:512]
    check(pm[510:512] == b"\x55\xAA" and pm[446 + 4] == 0xEE, "protective MBR")
    check(pm[446:450] == b"\x00\x00\x02\x00" and pm[451:454] == b"\xff\xff\xff"
          and struct.unpack("<II", pm[454:462]) == (1, min(n - 1, 0xFFFFFFFF)) and pm[462:510] == bytes(48),
          "protective MBR entry (UEFI 2.10 table 5-4)")

    def header(lba: int) -> Optional[Dict]:
        h = img[lba * ss:lba * ss + 92]
        if h[:8] != b"EFI PART":
            return None
        z = bytearray(h)
        z[16:20] = b"\0\0\0\0"
        if binascii.crc32(z) != struct.unpack("<I", h[16:20])[0]:
            return None
        cur, bak, fu, lu = struct.unpack("<QQQQ", h[24:56])
        elba, nent, esz, ecrc = struct.unpack("<QIII", h[72:92])
        ents = img[elba * ss:elba * ss + nent * esz]
        if binascii.crc32(ents) != ecrc or cur != lba:
            return None
        return {"current": cur, "backup": bak, "first_usable": fu, "last_usable": lu,
                "disk_guid": str(uuid.UUID(bytes_le=h[56:72])).upper(), "entries_lba": elba, "entries": ents,
                "esz": esz, "nent": nent}

    primary = header(1)
    backup = header(primary["backup"] if primary else n - 1)
    check(backup is not None, "backup GPT header invalid")
    use = primary or backup
    if primary:
        check(primary["entries"] == backup["entries"], "primary and backup entries differ")
    parts = []
    for k in range(use["nent"]):
        e = use["entries"][k * use["esz"]:(k + 1) * use["esz"]]
        if e[:16] == bytes(16):
            continue
        first, last, attrs = struct.unpack("<QQQ", e[32:56])
        name = e[56:128].decode("utf-16-le").split("\0")[0]
        parts.append({"number": k + 1, "type_guid": str(uuid.UUID(bytes_le=e[:16])).upper(),
                      "partition_guid": str(uuid.UUID(bytes_le=e[16:32])).upper(), "first_lba": first, "last_lba": last,
                      "attributes": attrs, "name": name})
    return {"primary_valid": primary is not None, "header": use, "partitions": parts}


def verify_gpt(it: Dict, all_items: Dict[str, Dict]) -> None:
    img = read(it["file"])
    ss = it["sector_size"]
    check(len(img) == ss * it["sectors"], "disk size")
    g = parse_gpt(img, ss)
    if ss != 512:  # a reader assuming 512-byte sectors must not find a GPT header at byte 512
        check(img[512:520] != b"EFI PART", "4Kn disk has a header at byte 512")
    check(g["primary_valid"] == it["primary_header_valid"], "primary header validity")
    h = g["header"]
    check((h["first_usable"], h["last_usable"], h["disk_guid"]) == (it["first_usable_lba"], it["last_usable_lba"],
                                                                     it["disk_guid"]), "header fields")
    got = {p["number"]: p for p in g["partitions"]}
    check(sorted(got) == sorted(p["number"] for p in it["partitions"]), "partition numbers")
    spans = sorted((p["first_lba"], p["last_lba"]) for p in g["partitions"])
    check(all(a[1] < b[0] for a, b in zip(spans, spans[1:])), "partitions overlap")
    for p in it["partitions"]:
        q = got[p["number"]]
        for k in ("name", "type_guid", "partition_guid", "first_lba", "last_lba", "attributes"):
            check(q[k] == p[k], f"partition {p['number']}: {k} {q[k]!r}")
        content = img[q["first_lba"] * ss:(q["last_lba"] + 1) * ss]
        check(sha(content) == p["content_sha256"], f"partition {p['number']}: content")
        if p.get("content_id"):
            inner = all_items[p["content_id"]]
            check(len(content) >= inner["bytes"], f"partition {p['number']}: shorter than {p['content_id']}")
            check(content[:inner["bytes"]] == read(inner["file"]), f"partition {p['number']}: {p['content_id']} differs")
        if p["type"] == "chromeos-kernel":
            a = q["attributes"]
            p["_kernel"] = ((a >> 48) & 15, (a >> 52) & 15, (a >> 56) & 1)


def verify_mbr(it: Dict) -> None:
    img = read(it["file"])
    ss = it["sector_size"]
    mbr = img[:512]
    check(mbr[510:512] == b"\x55\xAA", "MBR signature")
    check(struct.unpack("<I", mbr[440:444])[0] == int(it["disk_signature"], 16), "disk signature")
    found = []
    ext_start = None

    def chs_of(lba: int) -> Tuple[int, int, int]:
        c, rem = divmod(lba, 255 * 63)
        if c > 1023:
            return 1023, 254, 63
        hh, s = divmod(rem, 63)
        return c, hh, s + 1

    def chs_field(b: bytes) -> Tuple[int, int, int]:
        return b[2] | ((b[1] & 0xC0) << 2), b[0], b[1] & 63

    def ent(raw: bytes, base: int = 0) -> Tuple[int, int, int, int]:
        status, ptype = raw[0], raw[4]
        start, count = struct.unpack("<II", raw[8:16])
        if ptype:
            check(chs_field(raw[1:4]) == chs_of(base + start) and chs_field(raw[5:8]) == chs_of(base + start + count - 1),
                  f"CHS fields of an entry at LBA {base + start}")
        return status, ptype, start, count

    for k in range(4):
        status, ptype, start, count = ent(mbr[446 + 16 * k:462 + 16 * k])
        if not ptype:
            continue
        check(status in (0, 0x80), "status byte")
        kind = "extended" if ptype in (0x05, 0x0F) else "primary"
        found.append({"number": k + 1, "type_id": ptype, "first_lba": start, "sectors": count,
                      "bootable": status == 0x80, "kind": kind})
        if kind == "extended":
            ext_start = start
    ebrs = []
    num = 5
    ebr = ext_start
    while ebr is not None:
        ebrs.append(ebr)
        raw = img[ebr * ss:ebr * ss + 512]
        check(raw[510:512] == b"\x55\xAA", "EBR signature")
        check(raw[:446] == bytes(446) and raw[478:510] == bytes(32), "EBR has data outside its two entries")
        _, ptype, rel, count = ent(raw[446:462], ebr)
        found.append({"number": num, "type_id": ptype, "first_lba": ebr + rel, "sectors": count, "bootable": False,
                      "kind": "logical"})
        num += 1
        _, ntype, nrel, _ = ent(raw[462:478], ext_start)
        ebr = ext_start + nrel if ntype in (0x05, 0x0F) else None
    check(ebrs == it["ebr_lbas"], "EBR chain")
    for p, q in zip(sorted(it["partitions"], key=lambda x: x["number"]), sorted(found, key=lambda x: x["number"])):
        for k in ("number", "type_id", "first_lba", "sectors", "bootable", "kind"):
            check(p[k] == q[k], f"partition {p['number']}: {k}")
        if "content_sha256" in p:
            check(sha(img[q["first_lba"] * ss:(q["first_lba"] + q["sectors"]) * ss]) == p["content_sha256"],
                  f"partition {p['number']}: content")


# ================================================================ virtual disks

def vhd_checksum(raw: bytes, at: int) -> bool:
    z = bytearray(raw)
    z[at:at + 4] = b"\0\0\0\0"
    return struct.unpack(">I", raw[at:at + 4])[0] == (~sum(z)) & 0xFFFFFFFF


def read_vhd(data: bytes, it: Dict) -> bytes:
    foot = data[-512:]
    check(foot[:8] == b"conectix" and vhd_checksum(foot, 64), "VHD footer")
    size = struct.unpack(">Q", foot[48:56])[0]
    c, h, s = struct.unpack(">HBB", foot[56:60])
    check([c, h, s] == it["geometry"], "CHS geometry")
    dtype = struct.unpack(">I", foot[60:64])[0]
    if dtype == 2:
        check(it["disk_type"] == "fixed" and len(data) == size + 512, "fixed VHD size")
        return data[:-512]
    check(dtype == 3 and it["disk_type"] == "dynamic", "disk type")
    check(data[:512] == foot, "footer copy at the start")
    off = struct.unpack(">Q", foot[16:24])[0]
    dh = data[off:off + 1024]
    check(dh[:8] == b"cxsparse" and vhd_checksum(dh, 36), "dynamic header")
    bat_off, _, nent, bsize = struct.unpack(">QIII", dh[16:36])
    check(bat_off == it["bat_offset"] and bsize == it["block_size"], "BAT offset/block size")
    out = bytearray(size)
    alloc = []
    for b in range(nent):
        sec = struct.unpack(">I", data[bat_off + 4 * b:bat_off + 4 * b + 4])[0]
        alloc.append(sec != 0xFFFFFFFF)
        if sec == 0xFFFFFFFF:
            continue
        bm_bytes = (bsize // 512 + 7) // 8
        bm_len = (bm_bytes + 511) // 512 * 512
        bitmap = data[sec * 512:sec * 512 + bm_bytes]
        blk = data[sec * 512 + bm_len:sec * 512 + bm_len + bsize]
        # the builder (like Hyper-V for a block it writes whole) marks every sector present
        check(data[sec * 512:sec * 512 + bm_len] == b"\xff" * bm_bytes + bytes(bm_len - bm_bytes), "sector bitmap")
        for k in range(bsize // 512):
            if bitmap[k // 8] & (0x80 >> (k % 8)):
                out[b * bsize + k * 512:b * bsize + (k + 1) * 512] = blk[k * 512:(k + 1) * 512]
    check(alloc == it["blocks_allocated"], "allocated blocks")
    pad_end = bat_off + (4 * nent + 511) // 512 * 512
    check(data[bat_off + 4 * nent:pad_end] == b"\xff" * (pad_end - bat_off - 4 * nent), "BAT padding is not 0xFF")
    return bytes(out)


VHDX_GUID = {"2DC27766-F623-4200-9D64-115E9BFD4A08": "bat", "8B7CA206-4790-4B9A-B8FE-575F050F886E": "metadata",
             "CAA16737-FA36-4D43-B3B6-33F0AA44E76B": "file_parameters",
             "2FA54224-CD1B-4876-B211-5DBED83BF4B8": "virtual_disk_size",
             "BECA12AB-B2E6-4523-93EF-C309E000C746": "page83",
             "8141BF1D-A96F-4709-BA47-F233A8FAAB5F": "logical_sector",
             "CDA348C7-445D-4471-9CC9-E9885251C556": "physical_sector"}


def read_vhdx(data: bytes, it: Dict) -> bytes:
    check(data[:8] == b"vhdxfile", "file type identifier")
    heads = []
    for off in (65536, 131072):
        h = data[off:off + 4096]
        z = bytearray(h)
        z[4:8] = b"\0\0\0\0"
        if h[:4] == b"head" and struct.unpack("<I", h[4:8])[0] == crc32c(bytes(z)):
            heads.append((struct.unpack("<Q", h[8:16])[0], off, h))
    check([{"offset": o, "sequence": s} for s, o, _ in heads] == it["headers"], "headers")
    seq, _, h = max(heads)
    check(h[48:64] == bytes(16), "log GUID set: log replay needed")
    log_len, log_off = struct.unpack("<IQ", h[68:80])
    check(log_off == it["log_offset"] and log_len == 1 << 20, "log location")
    regions = {}
    for off in (196608, 262144):
        rt = data[off:off + 65536]
        z = bytearray(rt)
        z[4:8] = b"\0\0\0\0"
        check(rt[:4] == b"regi" and struct.unpack("<I", rt[4:8])[0] == crc32c(bytes(z)), "region table")
        count = struct.unpack("<I", rt[8:12])[0]
        r = {}
        for k in range(count):
            g, foff, ln, req = struct.unpack("<16sQII", rt[16 + 32 * k:48 + 32 * k])
            r[VHDX_GUID[str(uuid.UUID(bytes_le=g)).upper()]] = (foff, ln, req)
        regions[off] = r
    check(regions[196608] == regions[262144], "region tables differ")
    reg = regions[196608]
    moff = reg["metadata"][0]
    check(moff == it["metadata_offset"] and reg["bat"][0] == it["bat_offset"], "region offsets")
    mt = data[moff:moff + 65536]
    check(mt[:8] == b"metadata", "metadata table signature")
    items = {}
    names = []
    for k in range(struct.unpack("<H", mt[10:12])[0]):
        g, ioff, ln, flags = struct.unpack("<16sIII", mt[32 + 32 * k:48 + 32 * k + 12])
        name = VHDX_GUID[str(uuid.UUID(bytes_le=g)).upper()]
        names.append(name)
        items[name] = data[moff + ioff:moff + ioff + ln]
        check(bool(flags & 4), f"{name} not marked required")
    check(names == it["metadata_items"], "metadata items")
    bsize, fp_flags = struct.unpack("<II", items["file_parameters"])
    vsize = struct.unpack("<Q", items["virtual_disk_size"])[0]
    lss = struct.unpack("<I", items["logical_sector"])[0]
    pss = struct.unpack("<I", items["physical_sector"])[0]
    check((bsize, vsize, lss, pss) == (it["block_size"], it["virtual_size"], it["logical_sector_size"],
                                       it["physical_sector_size"]) and fp_flags == 0, "metadata values")
    chunk = (1 << 23) * lss // bsize
    check(chunk == it["chunk_ratio"], "chunk ratio")
    nblocks = (vsize + bsize - 1) // bsize
    boff = reg["bat"][0]
    out = bytearray(vsize)
    states = []
    for b in range(nblocks):
        e = struct.unpack("<Q", data[boff + 8 * (b + b // chunk):boff + 8 * (b + b // chunk) + 8])[0]
        state, foff = e & 7, e & ~0xFFFFF
        states.append({0: "NOT_PRESENT", 6: "FULLY_PRESENT"}.get(state, f"state {state}"))
        if state == 6:
            check(foff % (1 << 20) == 0 and foff + bsize <= len(data), "payload block offset")
            out[b * bsize:(b + 1) * bsize] = data[foff:foff + bsize][:vsize - b * bsize]
    check(states == it["block_states"], "block states")
    return bytes(out)


def read_qcow2(data: bytes, it: Dict) -> bytes:
    (magic, ver, bfo, bfs, cb, size, crypt, l1n, l1o, rto, rtc, nsnap, snapo, incompat, compat, autoclear,
     rorder, hlen) = struct.unpack(">4sIQIIQIIQQIIQQQQII", data[:104])
    check(magic == b"QFI\xfb" and ver == 3 and crypt == 0 and bfo == 0 and incompat == 0, "qcow2 header")
    check(cb == it["cluster_bits"] and size == it["virtual_size"] and rorder == it["refcount_order"], "header values")
    cs = 1 << cb
    p = hlen
    exts = []
    while True:
        t, ln = struct.unpack(">II", data[p:p + 8])
        if t == 0:
            break
        exts.append(t)
        p += 8 + ln + (-ln) % 8
    check(0x6803F857 in exts, "feature name table extension")
    refcounts: Dict[int, int] = {}
    for k in range(rtc * cs // 8):
        rb = struct.unpack(">Q", data[rto + 8 * k:rto + 8 * k + 8])[0]
        if rb:
            for j in range(cs // 2):
                v = struct.unpack(">H", data[rb + 2 * j:rb + 2 * j + 2])[0]
                if v:
                    refcounts[(k * (cs // 2)) + j] = v
    used = {0, rto // cs, l1o // cs}
    used |= {struct.unpack(">Q", data[rto + 8 * k:rto + 8 * k + 8])[0] // cs for k in range(rtc * cs // 8)} - {0}
    out = bytearray(size)
    states = []
    l2_per = cs // 8
    nclus = (size + cs - 1) // cs
    for c in range(nclus):
        l1e = struct.unpack(">Q", data[l1o + 8 * (c // l2_per):l1o + 8 * (c // l2_per) + 8])[0]
        l2o = l1e & 0x00FFFFFFFFFFFE00
        if not l2o:
            states.append("unallocated")
            continue
        used.add(l2o // cs)
        l2e = struct.unpack(">Q", data[l2o + 8 * (c % l2_per):l2o + 8 * (c % l2_per) + 8])[0]
        if l2e & (1 << 62):
            x = 62 - (cb - 8)
            off = l2e & ((1 << x) - 1)
            nsect = ((l2e >> x) & ((1 << (62 - x)) - 1)) + 1
            comp = data[off:(off & ~511) + nsect * 512]
            dz = zlib.decompressobj(-12)
            plain = dz.decompress(comp)
            check(dz.eof and len(plain) == cs, "compressed cluster does not inflate to one cluster")
            check(dz.unused_data == bytes(len(dz.unused_data)), "bytes after the compressed stream")
            out[c * cs:(c + 1) * cs] = plain
            used.add(off // cs)
            states.append("compressed")
        elif l2e & 1:
            states.append("zero")
        elif l2e & 0x00FFFFFFFFFFFE00:
            off = l2e & 0x00FFFFFFFFFFFE00
            check(l2e >> 63 == 1, "COPIED flag")
            out[c * cs:(c + 1) * cs] = data[off:off + cs]
            used.add(off // cs)
            states.append("normal")
        else:
            states.append("unallocated")
    check(states == it["cluster_states"], "cluster states")
    check(refcounts == {c: 1 for c in used}, f"refcounts {sorted(refcounts)} vs used {sorted(used)}")
    return bytes(out)


def verify_virtual(it: Dict, all_items: Dict[str, Dict]) -> None:
    data = read(it["file"])
    if it["kind"] in ("vhd-fixed", "vhd-dynamic"):
        disk = read_vhd(data, it)
    elif it["kind"] == "vhdx":
        disk = read_vhdx(data, it)
    else:
        disk = read_qcow2(data, it)
    check(sha(disk) == it["virtual_disk_sha256"], "virtual disk content")
    check(disk == read(all_items[it["disk"]]["file"]), f"virtual disk differs from {it['disk']}")


def verify_zstd(it: Dict, all_items: Dict[str, Dict]) -> None:
    out, info = unzstd(read(it["file"]))
    check(info == {k: it[k] for k in ("raw_blocks", "rle_blocks", "content_size")}, "zstd blocks")
    check(sha(out) == it["decompressed_sha256"] and out == read(all_items[it["decompresses_to"]]["file"]), "content")
    check(out[:8] == b"vhdxfile", "not a VHDX inside")


def verify_verity(it: Dict, all_items: Dict[str, Dict]) -> None:
    hd = read(it["file"])
    sb = hd[:512]
    sig, ver, htype, _uuid, alg, dbs, hbs, nblocks, slen = struct.unpack("<8sII16s32sIIQH", sb[:82])
    check(sig == b"verity\0\0" and ver == 1 and htype == 1 and alg.rstrip(b"\0") == b"sha256", "superblock")
    salt = sb[88:88 + slen]
    check(salt.hex() == it["salt"] and (dbs, hbs, nblocks) == (it["data_block_size"], it["hash_block_size"],
                                                                 it["data_blocks"]), "superblock values")
    data = read(all_items[it["data_image"]]["file"])
    check(len(data) == nblocks * dbs, "data size")
    # level sizes, bottom up
    per = hbs // 32
    sizes, n = [], nblocks
    while True:
        n = (n + per - 1) // per
        sizes.append(n)
        if n == 1:
            break
    check(list(reversed(sizes)) == it["level_blocks_top_first"], "level sizes")
    starts, pos = {}, hbs
    for lvl in reversed(range(len(sizes))):
        starts[lvl] = pos
        pos += sizes[lvl] * hbs
    check(pos == len(hd), "hash device size")
    below = [data[k * dbs:(k + 1) * dbs] for k in range(nblocks)]
    for lvl in range(len(sizes)):
        lv = hd[starts[lvl]:starts[lvl] + sizes[lvl] * hbs]
        for k, blk in enumerate(below):
            j = k * 32
            check(lv[j:j + 32] == hashlib.sha256(salt + blk).digest(), f"level {lvl} hash {k}")
        below = [lv[k * hbs:(k + 1) * hbs] for k in range(sizes[lvl])]
    check(hashlib.sha256(salt + below[0]).hexdigest() == it["root_hash"], "root hash")


# ================================================================ driver

def main() -> int:
    manifest = json.load(open(os.path.join(ROOT, "manifest.json"), encoding="utf-8"))
    by_id = {it["id"]: it for it in manifest["items"]}
    on_disk = sorted(os.path.relpath(os.path.join(dp, f), OUT).replace(os.sep, "/") for dp, _, fs in os.walk(OUT)
                     for f in fs)
    failures = 0
    if on_disk != sorted(it["file"] for it in manifest["items"]):
        print("BAD  files on disk differ from the manifest")
        failures += 1
    dispatch: Dict[str, Callable[[Dict], None]] = {
        "ext2": verify_ext, "ext4": verify_ext, "fat12": verify_fat, "fat16": verify_fat, "fat32": verify_fat,
        "disk-gpt": lambda it: verify_gpt(it, by_id), "disk-mbr": verify_mbr,
        "vhd-fixed": lambda it: verify_virtual(it, by_id), "vhd-dynamic": lambda it: verify_virtual(it, by_id),
        "vhdx": lambda it: verify_virtual(it, by_id), "qcow2": lambda it: verify_virtual(it, by_id),
        "zstd": lambda it: verify_zstd(it, by_id), "dm-verity": lambda it: verify_verity(it, by_id),
        "squashfs": verify_squashfs, "iso9660": lambda it: verify_iso9660(it, by_id),
    }
    for it in manifest["items"]:
        try:
            raw = read(it["file"])
            check(len(raw) == it["bytes"] and sha(raw) == it["sha256"], "file size or SHA-256")
            dispatch[it["kind"]](it)
            print(f"OK   {it['kind']:<12} {it['id']}")
        except (Bad, KeyError, ValueError, IndexError, struct.error, zlib.error, UnicodeDecodeError) as ex:
            print(f"BAD  {it['kind']:<12} {it['id']}: {type(ex).__name__}: {ex}")
            failures += 1
    if failures:
        print(f"{failures} FAILED")
        return 1
    print("ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
