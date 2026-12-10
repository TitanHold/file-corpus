#!/usr/bin/env python3
"""
build_corpus.py: write the disk-edge corpus (filesystems, partitioned disks and virtual disk
files) from source/spec.json, and write manifest.json.

Usage:  python3 build_corpus.py      (Python 3.12+, standard library only)

Every image is written here from its specification, with no mkfs, sgdisk, qemu-img or Hyper-V:
ext2/ext4 (the kernel's Documentation/filesystems/ext4 and e2fsprogs' headers), FAT12/16/32
(Microsoft's FAT specification, VFAT long names), GPT (UEFI 2.10 chapter 5) and MBR, VHD
(Microsoft's VHD specification), VHDX (MS-VHDX v1.0), qcow2 (qemu docs/interop/qcow2.txt),
dm-verity (kernel Documentation/admin-guide/device-mapper/verity.rst and veritysetup's
superblock), squashfs 4.0 (kernel Documentation/filesystems/squashfs.rst), ISO 9660 (ECMA-119)
with Joliet, Rock Ridge (SUSP 1.10, RRIP 1.10) and El Torito, Zstandard (RFC 8878, raw and RLE
blocks). Times, GUIDs, serial numbers and
allocation are fixed, so the output is byte-identical everywhere.
"""

from __future__ import annotations

import binascii
import datetime
import hashlib
import json
import os
import shutil
import struct
import uuid
from typing import Any, Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "formats")
SPEC = json.load(open(os.path.join(ROOT, "source", "spec.json"), encoding="utf-8"))
T0 = 1767323046
NSEC = 123456789  # sub-second part of every ext4 timestamp


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def write(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def expand(c: Dict) -> bytes:
    if "text" in c:
        return c["text"].encode("utf-8")
    if "pattern" in c:
        s = c["seed"]
        return bytes((i * 131 + s * 17 + i // 251) % 256 for i in range(c["pattern"]))
    if "zeros" in c:
        return bytes(c["zeros"])
    if "fill" in c:
        return bytes([c["byte"]]) * c["fill"]
    if "sparse" in c:
        out = bytearray(c["sparse"])
        for off, part in c["chunks"]:
            data = expand(part)
            out[off:off + len(data)] = data
        return bytes(out)
    raise ValueError(c)


def full_tree(tree: List[Dict]) -> List[Dict]:
    """Add an entry for every missing parent directory, then sort by path."""
    have = {e["path"].rstrip("/") for e in tree}
    out = list(tree)
    for e in tree:
        parts = e["path"].rstrip("/").split("/")[:-1]
        for k in range(1, len(parts) + 1):
            p = "/".join(parts[:k])
            if p not in have:
                have.add(p)
                out.append({"path": p + "/", "type": "dir", "mode": 0o755, "uid": 0, "gid": 0, "mtime": T0})
    return sorted(out, key=lambda e: e["path"].rstrip("/"))


# ================================================================ CRC32C

def _crc32c_table() -> List[int]:
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0x82F63B78 if c & 1 else c >> 1
        t.append(c)
    return t


CRC32C_T = _crc32c_table()


def crc32c_raw(crc: int, data: bytes) -> int:
    """Castagnoli CRC update without pre/post inversion (ext4's ext4_chksum)."""
    for b in data:
        crc = CRC32C_T[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return crc


def crc32c(data: bytes) -> int:
    """Standard CRC-32C (VHDX)."""
    return crc32c_raw(0xFFFFFFFF, data) ^ 0xFFFFFFFF


# ================================================================ ext2 / ext4

S_IFMT = {"file": 0o100000, "dir": 0o040000, "symlink": 0o120000, "chardev": 0o020000, "blockdev": 0o060000,
          "fifo": 0o010000}
FT = {"file": 1, "dir": 2, "chardev": 3, "blockdev": 4, "fifo": 5, "symlink": 7}
XATTR_INDEX = {"user.": 1, "trusted.": 4, "security.": 6}


def xattr_split(name: str) -> Tuple[int, bytes]:
    for prefix, idx in XATTR_INDEX.items():
        if name.startswith(prefix):
            return idx, name[len(prefix):].encode()
    raise ValueError(name)


def xattr_entry_hash(name: bytes, value: bytes) -> int:
    h = 0
    for c in name:
        h = ((h << 5) ^ (h >> 27) ^ c) & 0xFFFFFFFF
    padded = value + b"\0" * ((-len(value)) % 4)
    for k in range(0, len(padded), 4):
        h = ((h << 16) ^ (h >> 16) ^ struct.unpack("<I", padded[k:k + 4])[0]) & 0xFFFFFFFF
    return h


def xattr_entries(xattrs: Dict[str, str], value_base: int, region_end: int) -> Tuple[bytes, Dict[int, bytes], List]:
    """Entries (with end marker) and the values placed from region_end downwards.
    value_base: what e_value_offs is relative to. Returns (entries, {offset: value}, hashes)."""
    items = sorted(((*xattr_split(k), v.encode("utf-8")) for k, v in xattrs.items()),
                   key=lambda t: (t[0], len(t[1]), t[1]))
    ent, values, hashes = bytearray(), {}, []
    pos = region_end
    for idx, name, value in items:
        pos -= len(value) + (-len(value)) % 4
        h = xattr_entry_hash(name, value)
        hashes.append(h)
        values[pos] = value
        ent += struct.pack("<BBHIII", len(name), idx, pos - value_base, 0, len(value), h) + name
        ent += b"\0" * ((-len(ent)) % 4)
    ent += b"\0" * 4
    return bytes(ent), values, hashes


class ExtFS:
    def __init__(self, cfg: Dict) -> None:
        self.cfg = cfg
        self.ext4 = cfg["fs"] == "ext4"
        self.bs = cfg["block_size"]
        self.nblocks = cfg["blocks"]
        self.ninodes = cfg["inodes"]
        self.isize = 256
        self.img = bytearray(self.bs * self.nblocks)
        self.itable_blocks = self.ninodes * self.isize // self.bs
        # block 0 boot, 1 superblock, 2 group descriptors, 3 block bitmap, 4 inode bitmap, 5.. inode table
        self.bb, self.ib, self.it = 3, 4, 5
        self.next_block = self.it + self.itable_blocks
        self.used_blocks = set(range(1, self.next_block))
        self.used_inodes = set(range(1, 11))
        self.uuid = uuid.UUID(cfg["uuid"]).bytes
        self.seed = crc32c_raw(0xFFFFFFFF, self.uuid)
        self.inodes: Dict[int, Dict] = {}
        self.dirs = 0

    def alloc(self, n: int, gap_every: int = 0) -> List[int]:
        out = []
        while len(out) < n:
            if gap_every and out and len(out) % gap_every == 0 and self.next_block - 1 == out[-1]:
                self.next_block += 1  # leave one block free: the file gets another extent
            b = self.next_block
            assert b < self.nblocks, "filesystem full"
            self.next_block += 1
            self.used_blocks.add(b)
            out.append(b)
        return out

    def put(self, block: int, data: bytes) -> None:
        assert len(data) <= self.bs
        self.img[block * self.bs:block * self.bs + len(data)] = data

    # ---------------------------------------------------------------- inode data placement

    def place_data(self, data: bytes, sparse_chunks: Optional[List[Tuple[int, int]]] = None,
                   unwritten: bool = False) -> Tuple[bytes, int]:
        """Write data blocks; return (i_block bytes, number of 512-byte sectors used)."""
        nb = (len(data) + self.bs - 1) // self.bs
        if sparse_chunks is not None:
            logical = sorted({b for off, ln in sparse_chunks
                              for b in range(off // self.bs, (off + ln - 1) // self.bs + 1)})
        else:
            logical = list(range(nb))
        phys = self.alloc(len(logical), gap_every=24 if self.ext4 else 0)
        mapping = dict(zip(logical, phys))
        for lb, pb in mapping.items():
            if not unwritten:
                self.put(pb, data[lb * self.bs:(lb + 1) * self.bs])
        if self.ext4:
            return self.extents(mapping, unwritten), len(phys) * self.bs // 512
        return self.blockmap(mapping)

    def extents(self, mapping: Dict[int, int], unwritten: bool) -> bytes:
        runs: List[List[int]] = []
        for lb in sorted(mapping):
            pb = mapping[lb]
            if runs and runs[-1][0] + runs[-1][1] == lb and runs[-1][2] + runs[-1][1] == pb:
                runs[-1][1] += 1
            else:
                runs.append([lb, 1, pb])
        assert len(runs) <= 4, "more than 4 extents: needs an extent tree"
        out = struct.pack("<HHHHI", 0xF30A, len(runs), 4, 0, 0)
        for lb, ln, pb in runs:
            out += struct.pack("<IHHI", lb, ln + (32768 if unwritten else 0), pb >> 32, pb & 0xFFFFFFFF)
        return out.ljust(60, b"\0")

    def blockmap(self, mapping: Dict[int, int]) -> Tuple[bytes, int]:
        per = self.bs // 4
        iblock = [0] * 15
        meta = 0
        ind: Dict[str, Any] = {}
        for lb in sorted(mapping):
            pb = mapping[lb]
            if lb < 12:
                iblock[lb] = pb
            elif lb < 12 + per:
                if "s" not in ind:
                    ind["s"] = (self.alloc(1)[0], [0] * per)
                    meta += 1
                ind["s"][1][lb - 12] = pb
            else:
                k = lb - 12 - per
                assert k < per * per
                if "d" not in ind:
                    ind["d"] = (self.alloc(1)[0], [0] * per, {})
                    meta += 1
                hi, lo = divmod(k, per)
                if hi not in ind["d"][2]:
                    ind["d"][2][hi] = (self.alloc(1)[0], [0] * per)
                    ind["d"][1][hi] = ind["d"][2][hi][0]
                    meta += 1
                ind["d"][2][hi][1][lo] = pb
        if "s" in ind:
            iblock[12] = ind["s"][0]
            self.put(ind["s"][0], struct.pack(f"<{per}I", *ind["s"][1]))
        if "d" in ind:
            iblock[13] = ind["d"][0]
            self.put(ind["d"][0], struct.pack(f"<{per}I", *ind["d"][1]))
            for blk, ptrs in ind["d"][2].values():
                self.put(blk, struct.pack(f"<{per}I", *ptrs))
        return struct.pack("<15I", *iblock), (len(mapping) + meta) * self.bs // 512

    # ---------------------------------------------------------------- build

    def build(self, tree: List[Dict]) -> Dict:
        tree = full_tree(tree)
        ino_of: Dict[str, int] = {"": 2, "lost+found": 11}
        self.used_inodes |= {2, 11}
        nxt = 12
        for e in tree:
            if e["type"] != "hardlink":
                ino_of[e["path"].rstrip("/")] = nxt
                nxt += 1
        children: Dict[str, List[Tuple[str, int, str]]] = {"": [], "lost+found": []}
        children[""].append(("lost+found", 11, "dir"))
        links: Dict[int, int] = {}
        for e in tree:
            p = e["path"].rstrip("/")
            parent, name = (p.rsplit("/", 1) if "/" in p else ("", p))
            if e["type"] == "hardlink":
                ino, kind = ino_of[e["target"]], next(x["type"] for x in tree if x["path"] == e["target"])
            else:
                ino, kind = ino_of[p], e["type"]
                if kind == "dir":
                    children[p] = []
            children[parent].append((name, ino, kind))
            links[ino] = links.get(ino, 0) + 1
        # shared xattr blocks (ext2 style: one block per distinct attribute set)
        xblocks: Dict[str, Tuple[int, int]] = {}
        manifest_entries = []
        root_dirs = [("", {"path": "", "type": "dir", "mode": 0o755, "uid": 0, "gid": 0, "mtime": T0}),
                     ("lost+found", {"path": "lost+found/", "type": "dir", "mode": 0o700, "uid": 0, "gid": 0,
                                     "mtime": T0})]
        entries = root_dirs + [(e["path"].rstrip("/"), e) for e in tree if e["type"] != "hardlink"]
        # directories first need their data blocks; write files in tree order
        for p, e in entries:
            ino = ino_of[p]
            self.used_inodes.add(ino)
            kind = e["type"]
            xattrs = e.get("xattrs", {})
            iblock, sectors, size, flags = b"\0" * 60, 0, 0, 0
            content = b""
            if kind == "file":
                content = expand(e["content"])
                size = len(content)
                sparse = None
                if "sparse" in e["content"]:
                    sparse = [(off, len(expand(part))) for off, part in e["content"]["chunks"]]
                if size:
                    iblock, sectors = self.place_data(content, sparse, unwritten=e.get("fallocate", False))
            elif kind == "dir":
                kids = sorted(children[p], key=lambda c: c[0])
                parent_ino = 2 if p in ("", "lost+found") or "/" not in p else ino_of[p.rsplit("/", 1)[0]]
                if p != "" and "/" not in p:
                    parent_ino = 2
                blocks = self.dir_blocks(ino, parent_ino, kids)
                size = len(blocks) * self.bs
                iblock, sectors = self.place_data(b"".join(blocks))
                links[ino] = 2 + sum(1 for c in kids if c[2] == "dir")
                self.dirs += 1
                if self.ext4:  # directory blocks carry a checksum tail: recompute in place
                    pass
            elif kind == "symlink":
                target = e["target"].encode("utf-8")
                size = len(target)
                if size < 60:
                    iblock = target.ljust(60, b"\0")
                else:
                    iblock, sectors = self.place_data(target)
            elif kind in ("chardev", "blockdev"):
                iblock = struct.pack("<I", (e["major"] << 8) | e["minor"]).ljust(60, b"\0")
            if self.ext4 and (kind in ("file", "dir") or (kind == "symlink" and size >= 60)):
                flags |= 0x80000  # EXT4_EXTENTS_FL
                if kind == "file" and not size:
                    iblock = struct.pack("<HHHHI", 0xF30A, 0, 4, 0, 0).ljust(60, b"\0")
            acl = 0
            in_inode_x = b""
            if xattrs and not self.ext4:
                key = json.dumps(xattrs, sort_keys=True)
                if key not in xblocks:
                    blk = self.alloc(1)[0]
                    xblocks[key] = (blk, 0)
                blk, refs = xblocks[key]
                xblocks[key] = (blk, refs + 1)
                acl = blk
                sectors += self.bs // 512
            elif xattrs:
                in_inode_x = b"x"
            self.inodes[ino] = {"kind": kind, "mode": S_IFMT[kind] | e["mode"], "uid": e["uid"], "gid": e["gid"],
                                "size": size, "iblock": iblock, "sectors": sectors, "flags": flags,
                                "links": links.get(ino, 1), "mtime": e["mtime"], "acl": acl,
                                "xattrs": xattrs if in_inode_x else None}
            rec: Dict[str, Any] = {"path": p + ("/" if kind == "dir" and p else ""), "type": kind, "inode": ino,
                                   "mode": e["mode"], "uid": e["uid"], "gid": e["gid"], "mtime": e["mtime"],
                                   "links": links.get(ino, 1)}
            if self.ext4:
                rec["mtime_ns"] = NSEC
            if kind == "file":
                rec.update(size=size, sha256=sha256(content))
                if e.get("fallocate"):
                    rec["unwritten_extent"] = True
                if "sparse" in e["content"]:
                    rec["sparse_data"] = [[off, len(expand(part))] for off, part in e["content"]["chunks"]]
            if kind == "symlink":
                rec["target"] = e["target"]
                rec["fast_symlink"] = size < 60
            if kind in ("chardev", "blockdev"):
                rec.update(major=e["major"], minor=e["minor"])
            if xattrs:
                rec["xattrs"] = xattrs
                rec["xattrs_in"] = "inode" if self.ext4 else "block"
            if p == "":
                rec["path"] = "/"
            manifest_entries.append(rec)
        for e in tree:
            if e["type"] == "hardlink":
                manifest_entries.append({"path": e["path"], "type": "hardlink", "target": e["target"],
                                         "inode": ino_of[e["target"]]})
        for key, (blk, refs) in xblocks.items():
            self.put(blk, self.xattr_block(json.loads(key), refs, blk))
        for ino, info in self.inodes.items():
            self.write_inode(ino, info)
        if self.ext4:
            self.dir_checksums(ino_of, children)
        self.write_meta()
        return {"entries": sorted(manifest_entries, key=lambda r: r["path"]),
                "xattr_blocks": [{"block": blk, "refcount": refs, "xattrs": json.loads(k)} for k, (blk, refs) in xblocks.items()]}

    def dir_blocks(self, ino: int, parent: int, kids: List[Tuple[str, int, str]]) -> List[bytes]:
        ents = [(".", ino, "dir"), ("..", parent, "dir")] + kids
        limit = self.bs - (12 if self.ext4 else 0)
        blocks, cur = [], []
        used = 0
        for name, i, kind in ents:
            nb = name.encode("utf-8")
            need = (8 + len(nb) + 3) // 4 * 4
            if used + need > limit:
                blocks.append(cur)
                cur, used = [], 0
            cur.append((nb, i, kind, need))
            used += need
        blocks.append(cur)
        out = []
        for blk in blocks:
            raw = bytearray()
            for k, (nb, i, kind, need) in enumerate(blk):
                rec_len = need if k < len(blk) - 1 else limit - len(raw)
                raw += struct.pack("<IHBB", i, rec_len, len(nb), FT[kind]) + nb
                raw += b"\0" * (rec_len - 8 - len(nb))
            if self.ext4:
                raw += struct.pack("<IHBBI", 0, 12, 0, 0xDE, 0)  # checksum filled in later
            out.append(bytes(raw))
        return out

    def dir_checksums(self, ino_of: Dict[str, int], children: Dict) -> None:
        for ino, info in self.inodes.items():
            if info["kind"] != "dir":
                continue
            for pb in self.extent_blocks(info["iblock"]):
                off = pb * self.bs
                blk = self.img[off:off + self.bs]
                c = crc32c_raw(self.seed, struct.pack("<I", ino))
                c = crc32c_raw(c, struct.pack("<I", 0))
                c = crc32c_raw(c, bytes(blk[:self.bs - 12]))
                self.img[off + self.bs - 4:off + self.bs] = struct.pack("<I", c)

    def extent_blocks(self, iblock: bytes) -> List[int]:
        n = struct.unpack("<H", iblock[2:4])[0]
        out = []
        for k in range(n):
            lb, ln, hi, lo = struct.unpack("<IHHI", iblock[12 + 12 * k:24 + 12 * k])
            out += list(range((hi << 32) | lo, ((hi << 32) | lo) + (ln & 0x7FFF)))
        return out

    def xattr_block(self, xattrs: Dict[str, str], refs: int, blk: int) -> bytes:
        ent, values, hashes = xattr_entries(xattrs, 0, self.bs)
        block = bytearray(self.bs)
        block[32:32 + len(ent)] = ent
        for off, v in values.items():
            block[off:off + len(v)] = v
        h = 0
        for eh in hashes:
            h = ((h << 16) ^ (h >> 16) ^ eh) & 0xFFFFFFFF
        block[0:32] = struct.pack("<IIIII", 0xEA020000, refs, 1, h, 0) + bytes(12)
        if self.ext4:
            c = crc32c_raw(self.seed, struct.pack("<Q", blk))
            c = crc32c_raw(c, bytes(block))
            block[16:20] = struct.pack("<I", c)
        return bytes(block)

    def write_inode(self, ino: int, info: Dict) -> None:
        raw = bytearray(self.isize)
        size = info["size"]
        struct.pack_into("<HHIIIIIHHII", raw, 0, info["mode"] & 0xFFFF, info["uid"] & 0xFFFF, size & 0xFFFFFFFF,
                         info["mtime"], info["mtime"], info["mtime"], 0, info["gid"] & 0xFFFF, info["links"],
                         info["sectors"], info["flags"])
        raw[0x28:0x64] = info["iblock"]
        struct.pack_into("<III", raw, 0x64, 0, info["acl"], size >> 32)
        struct.pack_into("<HHHH", raw, 0x74, 0, 0, info["uid"] >> 16, info["gid"] >> 16)
        if self.ext4:
            extra = NSEC << 2
            struct.pack_into("<HHIIIIIII", raw, 0x80, 32, 0, extra, extra, extra, info["mtime"], extra, 0, 0)
            if info["xattrs"]:
                base = 0x80 + 32
                raw[base:base + 4] = struct.pack("<I", 0xEA020000)
                ent, values, _ = xattr_entries(info["xattrs"], base + 4, self.isize)
                raw[base + 4:base + 4 + len(ent)] = ent
                for off, v in values.items():
                    raw[off:off + len(v)] = v
            c = crc32c_raw(self.seed, struct.pack("<I", ino))
            c = crc32c_raw(c, struct.pack("<I", 0))
            c = crc32c_raw(c, bytes(raw))
            struct.pack_into("<H", raw, 0x7C, c & 0xFFFF)
            struct.pack_into("<H", raw, 0x82, c >> 16)
        off = self.it * self.bs + (ino - 1) * self.isize
        self.img[off:off + self.isize] = raw

    def write_meta(self) -> None:
        bpg = 8 * self.bs
        bbm = bytearray(self.bs)
        for b in self.used_blocks:
            bbm[(b - 1) // 8] |= 1 << ((b - 1) % 8)
        for bit in range(self.nblocks - 1, bpg):  # padding past the end of the filesystem
            bbm[bit // 8] |= 1 << (bit % 8)
        ibm = bytearray(self.bs)
        for i in self.used_inodes:
            ibm[(i - 1) // 8] |= 1 << ((i - 1) % 8)
        for bit in range(self.ninodes, 8 * self.bs):
            ibm[bit // 8] |= 1 << (bit % 8)
        self.put(self.bb, bytes(bbm))
        self.put(self.ib, bytes(ibm))
        free_blocks = self.nblocks - 1 - len(self.used_blocks)
        free_inodes = self.ninodes - len(self.used_inodes)
        gd = bytearray(32)
        flags = 0x4 if self.ext4 else 0  # EXT4_BG_INODE_ZEROED
        unused = self.ninodes - max(self.used_inodes) if self.ext4 else 0
        struct.pack_into("<IIIHHHHIHHHH", gd, 0, self.bb, self.ib, self.it, free_blocks, free_inodes, self.dirs,
                         flags, 0, 0, 0, unused, 0)
        if self.ext4:
            struct.pack_into("<H", gd, 0x18, crc32c_raw(self.seed, bytes(bbm)) & 0xFFFF)
            struct.pack_into("<H", gd, 0x1A, crc32c_raw(self.seed, bytes(ibm[:self.ninodes // 8])) & 0xFFFF)
            c = crc32c_raw(self.seed, struct.pack("<I", 0))
            c = crc32c_raw(c, bytes(gd[:0x1E]) + b"\0\0")
            struct.pack_into("<H", gd, 0x1E, c & 0xFFFF)
        self.put(2, bytes(gd))
        sb = bytearray(1024)
        compat, incompat, ro = 0x8, 0x2, 0x1 | 0x2
        if self.ext4:
            incompat |= 0x40 | 0x200
            ro |= 0x8 | 0x20 | 0x40 | 0x400
        struct.pack_into("<13I", sb, 0, self.ninodes, self.nblocks, 0, free_blocks, free_inodes, 1, 0, 0, bpg, bpg,
                         self.ninodes, 0, T0)
        struct.pack_into("<HhHHHH", sb, 0x34, 0, -1, 0xEF53, 1, 1, 0)
        struct.pack_into("<IIIIHHIHHIII", sb, 0x40, T0, 0, 0, 1, 0, 0, 11, self.isize, 0, compat, incompat, ro)
        sb[0x68:0x78] = self.uuid
        sb[0x78:0x88] = self.cfg["label"].encode().ljust(16, b"\0")
        sb[0x88:0x88 + 1] = b"/"
        struct.pack_into("<I", sb, 0x108, T0)
        if self.ext4:
            struct.pack_into("<HH", sb, 0x15C, 32, 32)
            sb[0x174] = 4  # s_log_groups_per_flex
            sb[0x175] = 1  # s_checksum_type: crc32c
            struct.pack_into("<I", sb, 0x3FC, crc32c_raw(0xFFFFFFFF, bytes(sb[:0x3FC])))
        self.img[1024:2048] = sb

    def summary(self) -> Dict:
        return {"block_size": self.bs, "blocks": self.nblocks, "inodes": self.ninodes, "inode_size": self.isize,
                "free_blocks": self.nblocks - 1 - len(self.used_blocks), "free_inodes": self.ninodes - len(self.used_inodes),
                "label": self.cfg["label"], "uuid": self.cfg["uuid"],
                "features": (["ext_attr", "filetype", "sparse_super", "large_file"]
                             + (["extents", "flex_bg", "huge_file", "dir_nlink", "extra_isize", "metadata_csum"]
                                if self.ext4 else []))}


# ================================================================ FAT

def dos_datetime(t: int) -> Tuple[int, int]:
    d = datetime.datetime.fromtimestamp(t, datetime.timezone.utc)
    return ((d.year - 1980) << 9) | (d.month << 5) | d.day, (d.hour << 11) | (d.minute << 5) | (d.second // 2)


def lfn_checksum(short: bytes) -> int:
    s = 0
    for b in short:
        s = (((s & 1) << 7) + (s >> 1) + b) & 0xFF
    return s


VALID_SFN = set(b"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!#$%&'()-@^_`{}~")


def short_name(name: str, taken: set) -> Tuple[bytes, int, bool]:
    """(11-byte short name, NT case flags, needs LFN)."""
    base, ext = (name.rsplit(".", 1) if "." in name[1:] else (name, ""))
    fits = (len(base) <= 8 and len(ext) <= 3 and all(c.upper().encode() in [bytes([x]) for x in VALID_SFN]
                                                     for c in base + ext if c) and "." not in base)
    if fits and (base.isupper() or not any(c.isalpha() for c in base)) and (ext.isupper() or not any(c.isalpha() for c in ext)):
        return base.encode().ljust(8) + ext.encode().ljust(3), 0, False
    if fits and (base.islower() or not any(c.isalpha() for c in base)) and (ext.islower() or not any(c.isalpha() for c in ext)):
        flags = (0x08 if any(c.isalpha() for c in base) else 0) | (0x10 if any(c.isalpha() for c in ext) else 0)
        return base.upper().encode().ljust(8) + ext.upper().encode().ljust(3), flags, False

    def clean(s: str) -> bytes:
        out = bytearray()
        for c in s.upper():
            if c in " .":
                continue
            b = c.encode("ascii", "replace") if ord(c) < 128 else b"_"
            out += b if b[0] in VALID_SFN else b"_"
        return bytes(out)

    b, e = clean(base), clean(ext)[:3]
    n = 1
    while True:
        tail = b"~%d" % n
        cand = b[:8 - len(tail)] + tail
        sfn = cand.ljust(8) + e.ljust(3)
        if sfn not in taken:
            return sfn, 0, True
        n += 1


def lfn_entries(name: str, chk: int) -> List[bytes]:
    units = name.encode("utf-16-le")
    units += b"\0\0" if len(units) % 26 else b""
    units += b"\xff\xff" * ((-(len(units) // 2)) % 13)
    parts = [units[k:k + 26] for k in range(0, len(units), 26)]
    out = []
    for k, p in enumerate(parts):
        ordv = (k + 1) | (0x40 if k == len(parts) - 1 else 0)
        out.append(bytes([ordv]) + p[0:10] + bytes([0x0F, 0, chk]) + p[10:22] + b"\0\0" + p[22:26])
    return list(reversed(out))


class FatFS:
    def __init__(self, cfg: Dict) -> None:
        self.cfg = cfg
        self.kind = cfg["fs"]
        self.bits = {"fat12": 12, "fat16": 16, "fat32": 32}[self.kind]
        self.ss = 512
        self.total = cfg["sectors"]
        self.spc = cfg["cluster_sectors"]
        self.nfats = 2
        self.rsvd = 32 if self.bits == 32 else 1
        self.root_ents = 0 if self.bits == 32 else 512
        self.root_secs = self.root_ents * 32 // self.ss
        fatsz = 1
        while True:
            data = self.total - self.rsvd - self.nfats * fatsz - self.root_secs
            clusters = data // self.spc
            if fatsz * self.ss * 8 // (32 if self.bits == 32 else self.bits) >= clusters + 2:
                break
            fatsz += 1
        self.fatsz, self.clusters = fatsz, clusters
        want = 12 if clusters < 4085 else 16 if clusters < 65525 else 32
        assert want == self.bits, f"{self.kind}: {clusters} clusters make it FAT{want}"
        self.data_start = self.rsvd + self.nfats * fatsz + self.root_secs
        self.img = bytearray(self.total * self.ss)
        self.fat = [0] * (clusters + 2)
        self.fat[0] = {12: 0xFF8, 16: 0xFFF8, 32: 0x0FFFFFF8}[self.bits]
        self.fat[1] = self.eoc = {12: 0xFFF, 16: 0xFFFF, 32: 0x0FFFFFFF}[self.bits]
        self.next = 2

    def alloc(self, n: int) -> List[int]:
        out = list(range(self.next, self.next + n))
        self.next += n
        assert self.next <= self.clusters + 2
        return out

    def chain(self, clusters: List[int]) -> None:
        for a, b in zip(clusters, clusters[1:]):
            self.fat[a] = b
        if clusters:
            self.fat[clusters[-1]] = self.eoc

    def cluster_off(self, c: int) -> int:
        return (self.data_start + (c - 2) * self.spc) * self.ss

    def write_clusters(self, clusters: List[int], data: bytes) -> None:
        cs = self.spc * self.ss
        for k, c in enumerate(clusters):
            part = data[k * cs:(k + 1) * cs]
            off = self.cluster_off(c)
            self.img[off:off + len(part)] = part

    def entry(self, sfn: bytes, attr: int, nt: int, cluster: int, size: int, t: int) -> bytes:
        d, tm = dos_datetime(t)
        return struct.pack("<11sBBBHHHHHHHI", sfn, attr, nt, 0, tm, d, d, cluster >> 16, tm, d, cluster & 0xFFFF, size)

    def build(self, tree: List[Dict], fragmented: str, deleted_name: str) -> Dict:
        tree = full_tree(tree)
        cs = self.spc * self.ss
        records: List[Dict] = []
        dirs = [""] + [e["path"].rstrip("/") for e in tree if e["type"] == "dir"]
        kids: Dict[str, List[Dict]] = {d: [] for d in dirs}
        for e in tree:
            p = e["path"].rstrip("/")
            parent = p.rsplit("/", 1)[0] if "/" in p else ""
            kids[parent].append(e)
        sizes: Dict[str, int] = {}
        for d in dirs:
            n = 0 if d == "" else 2
            for e in kids[d]:
                name = e["path"].rstrip("/").rsplit("/", 1)[-1]
                n += 1 + ((len(name.encode("utf-16-le")) // 2 + 12) // 13 if short_name(name, set())[2] else 0)
            if d == "":
                n += 2  # volume label + deleted entry
            sizes[d] = n * 32
        dir_cl: Dict[str, List[int]] = {}

        def alloc_dir(d: str) -> None:
            dir_cl[d] = self.alloc(max(1, (sizes[d] + 32 + cs - 1) // cs))  # room for an end marker
            self.chain(dir_cl[d])

        if self.bits == 32:
            alloc_dir("")  # the FAT32 root directory starts at cluster 2 (BPB_RootClus), as mkfs.fat puts it
        # then the files, then the other directories
        first: Dict[str, int] = {}
        for e in tree:
            p = e["path"].rstrip("/")
            if e["type"] == "file":
                data = expand(e["content"])
                n = (len(data) + cs - 1) // cs
                cl = self.alloc(n)
                if p == fragmented:
                    cl = cl[n // 2:] + cl[:n // 2]
                self.chain(cl)
                self.write_clusters(cl, data)
                first[p] = cl[0] if cl else 0
                records.append({"path": p, "type": "file", "size": len(data), "sha256": sha256(data),
                                "first_cluster": first[p], "fragmented": p == fragmented, "mtime": e["mtime"]})
        # the deleted file's data stays on disk, its clusters are free
        del_data = b"this file was deleted; its directory entry starts with 0xE5\n"
        del_cl = self.alloc(1)
        self.write_clusters(del_cl, del_data)
        for d in dirs:
            if d != "":
                alloc_dir(d)
        for d in dirs:
            raw = bytearray()
            taken: set = set()
            if d != "":
                cl = dir_cl[d][0]
                parent = d.rsplit("/", 1)[0] if "/" in d else ""
                pcl = 0 if parent == "" else dir_cl[parent][0]
                raw += self.entry(b".          ", 0x10, 0, cl, 0, T0)
                raw += self.entry(b"..         ", 0x10, 0, pcl, 0, T0)
            else:
                raw += self.entry(self.cfg["label"].encode().ljust(11)[:11], 0x08, 0, 0, 0, T0)
            for e in sorted(kids[d], key=lambda x: x["path"]):
                p = e["path"].rstrip("/")
                name = p.rsplit("/", 1)[-1]
                sfn, nt, need_lfn = short_name(name, taken)
                taken.add(sfn)
                if need_lfn:
                    for le in lfn_entries(name, lfn_checksum(sfn)):
                        raw += le
                if e["type"] == "dir":
                    raw += self.entry(sfn, 0x10, nt, dir_cl[p][0], 0, e["mtime"])
                else:
                    size = len(expand(e["content"]))
                    raw += self.entry(sfn, 0x20, nt, first[p], size, e["mtime"])
                rec = next((r for r in records if r["path"] == p), None)
                if rec is None:
                    rec = {"path": p + "/", "type": "dir", "mtime": e["mtime"], "first_cluster": dir_cl[p][0]}
                    records.append(rec)
                rec["short_name"] = (sfn[:8].rstrip() + (b"." + sfn[8:].rstrip() if sfn[8:].strip() else b"")).decode()
                rec["long_name"] = need_lfn
                rec["nt_case_flags"] = nt
            if d == "":
                ent = bytearray(self.entry(b"DELETED TXT", 0x20, 0, del_cl[0], len(del_data), T0))
                ent[0] = 0xE5
                raw += ent
            if d == "" and self.bits != 32:
                off = (self.rsvd + self.nfats * self.fatsz) * self.ss
                assert len(raw) <= self.root_ents * 32
                self.img[off:off + len(raw)] = raw
            else:
                self.write_clusters(dir_cl[d], bytes(raw))
        self.write_fat()
        self.write_boot()
        free = sum(1 for v in self.fat[2:] if v == 0)
        return {"entries": sorted(records, key=lambda r: r["path"]),
                "deleted": {"short_name": "?ELETED.TXT", "cluster": del_cl[0], "size": len(del_data),
                            "sha256": sha256(del_data)},
                "geometry": {"fat_bits": self.bits, "bytes_per_sector": self.ss, "sectors_per_cluster": self.spc,
                             "reserved_sectors": self.rsvd, "fats": self.nfats, "fat_sectors": self.fatsz,
                             "root_entries": self.root_ents, "total_sectors": self.total, "clusters": self.clusters,
                             "free_clusters": free, "label": self.cfg["label"], "serial": self.cfg["serial"]}}

    def write_fat(self) -> None:
        if self.bits == 12:
            raw = bytearray((len(self.fat) * 3 + 1) // 2)
            for i, v in enumerate(self.fat):
                o = i * 3 // 2
                if i % 2 == 0:
                    raw[o] = v & 0xFF
                    raw[o + 1] = (raw[o + 1] & 0xF0) | (v >> 8)
                else:
                    raw[o] = (raw[o] & 0x0F) | ((v & 0xF) << 4)
                    raw[o + 1] = v >> 4
        elif self.bits == 16:
            raw = bytearray(struct.pack(f"<{len(self.fat)}H", *self.fat))
        else:
            raw = bytearray(struct.pack(f"<{len(self.fat)}I", *self.fat))
        for k in range(self.nfats):
            off = (self.rsvd + k * self.fatsz) * self.ss
            self.img[off:off + len(raw)] = raw

    def write_boot(self) -> None:
        bs = bytearray(512)
        serial = int(self.cfg["serial"], 16)
        tot16, tot32 = (self.total, 0) if self.total < 65536 else (0, self.total)
        bs[0:3] = b"\xEB\x58\x90" if self.bits == 32 else b"\xEB\x3C\x90"
        bs[3:11] = b"CORPUS  "
        struct.pack_into("<HBHBHHBHHHII", bs, 11, self.ss, self.spc, self.rsvd, self.nfats, self.root_ents, tot16,
                         0xF8, 0 if self.bits == 32 else self.fatsz, 32, 2, 0, tot32)
        label = self.cfg["label"].encode().ljust(11)[:11]
        if self.bits == 32:
            struct.pack_into("<IHHIHH", bs, 36, self.fatsz, 0, 0, 2, 1, 6)
            struct.pack_into("<BBBI", bs, 64, 0x80, 0, 0x29, serial)
            bs[71:82] = label
            bs[82:90] = b"FAT32   "
        else:
            struct.pack_into("<BBBI", bs, 36, 0x80, 0, 0x29, serial)
            bs[43:54] = label
            bs[54:62] = (b"FAT12   " if self.bits == 12 else b"FAT16   ")
        bs[510:512] = b"\x55\xAA"
        self.img[0:512] = bs
        if self.bits == 32:
            fsi = bytearray(512)
            free = sum(1 for v in self.fat[2:] if v == 0)
            struct.pack_into("<I", fsi, 0, 0x41615252)
            struct.pack_into("<III", fsi, 484, 0x61417272, free, self.next)
            struct.pack_into("<I", fsi, 508, 0xAA550000)
            self.img[512:1024] = fsi
            self.img[6 * 512:7 * 512] = bs
            self.img[7 * 512:8 * 512] = fsi


# ================================================================ zstd (raw and RLE blocks)

M64 = (1 << 64) - 1
P1, P2, P3, P4, P5 = (0x9E3779B185EBCA87, 0xC2B2AE3D27D4EB4F, 0x165667B19E3779F9, 0x85EBCA77C2B2AE63,
                      0x27D4EB2F165667C5)


def _rotl(x: int, r: int) -> int:
    return ((x << r) | (x >> (64 - r))) & M64


def xxh64(data: bytes) -> int:
    def rnd(acc: int, lane: int) -> int:
        return (_rotl((acc + lane * P2) & M64, 31) * P1) & M64

    n, i = len(data), 0
    if n >= 32:
        v = [(P1 + P2) & M64, P2, 0, (-P1) & M64]
        lanes = struct.unpack_from(f"<{(n // 32) * 4}Q", data)
        for k in range(0, len(lanes), 4):
            v = [rnd(v[0], lanes[k]), rnd(v[1], lanes[k + 1]), rnd(v[2], lanes[k + 2]), rnd(v[3], lanes[k + 3])]
        i = (n // 32) * 32
        h = (_rotl(v[0], 1) + _rotl(v[1], 7) + _rotl(v[2], 12) + _rotl(v[3], 18)) & M64
        for k in range(4):
            h = ((h ^ rnd(0, v[k])) * P1 + P4) & M64
    else:
        h = P5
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


def zstd_frame(data: bytes) -> Tuple[bytes, Dict]:
    size = len(data)
    assert 65536 + 256 <= size < 1 << 32
    out = bytearray(struct.pack("<I", 0xFD2FB528) + bytes([0x04 | 0x20 | (2 << 6)]) + struct.pack("<I", size))
    raw_blocks = rle_blocks = 0
    chunks = [data[j:j + 131072] for j in range(0, size, 131072)]
    for k, part in enumerate(chunks):
        last = 1 if k == len(chunks) - 1 else 0
        if part.count(part[0]) == len(part):
            out += (last | (1 << 1) | (len(part) << 3)).to_bytes(3, "little") + part[:1]
            rle_blocks += 1
        else:
            out += (last | (len(part) << 3)).to_bytes(3, "little") + part
            raw_blocks += 1
    out += struct.pack("<I", xxh64(data) & 0xFFFFFFFF)
    return bytes(out), {"raw_blocks": raw_blocks, "rle_blocks": rle_blocks, "content_size": size}


# ================================================================ deflate (fixed Huffman, small window)

def deflate(data: bytes, window: int = 4096) -> bytes:
    def rev(c: int, n: int) -> int:
        r = 0
        for _ in range(n):
            r = (r << 1) | (c & 1)
            c >>= 1
        return r

    def litlen(sym: int) -> Tuple[int, int]:
        if sym < 144:
            return rev(0x30 + sym, 8), 8
        if sym < 256:
            return rev(0x190 + sym - 144, 9), 9
        if sym < 280:
            return rev(sym - 256, 7), 7
        return rev(0xC0 + sym - 280, 8), 8

    lbase = [3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163,
             195, 227, 258]
    lext = [0] * 8 + [1] * 4 + [2] * 4 + [3] * 4 + [4] * 4 + [5] * 4 + [0]
    dbase = [1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537, 2049, 3073,
             4097, 6145, 8193, 12289, 16385, 24577]
    dext = [0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13]
    out, acc, nbits = bytearray(), 0, 0

    def bits(v: int, n: int) -> None:
        nonlocal acc, nbits
        acc |= v << nbits
        nbits += n
        while nbits >= 8:
            out.append(acc & 0xFF)
            acc >>= 8
            nbits -= 8

    bits(1, 1)
    bits(1, 2)
    i, n = 0, len(data)
    heads: Dict[bytes, List[int]] = {}
    while i < n:
        best = dist = 0
        if i + 3 <= n:
            for j in reversed(heads.get(data[i:i + 3], [])[-8:]):
                if i - j > window:
                    break
                ln = 0
                while ln < 258 and i + ln < n and data[j + ln] == data[i + ln]:
                    ln += 1
                if ln > best:
                    best, dist = ln, i - j
        if best >= 3:
            s = max(k for k in range(29) if lbase[k] <= best)
            bits(*litlen(257 + s))
            if lext[s]:
                bits(best - lbase[s], lext[s])
            ds = max(k for k in range(30) if dbase[k] <= dist)
            bits(rev(ds, 5), 5)
            if dext[ds]:
                bits(dist - dbase[ds], dext[ds])
            for p in range(i, min(i + best, n - 2)):
                heads.setdefault(data[p:p + 3], []).append(p)
            i += best
        else:
            bits(*litlen(data[i]))
            if i + 3 <= n:
                heads.setdefault(data[i:i + 3], []).append(i)
            i += 1
    bits(*litlen(256))
    if nbits:
        bits(0, 8 - nbits)
    return bytes(out)


# ================================================================ squashfs 4.0

SQ_COMP = {"gzip": 1, "zstd": 6}
SQ_FLAGS = {"UNCOMPRESSED_INODES": 0x0001, "UNCOMPRESSED_DATA": 0x0002, "UNCOMPRESSED_FRAGMENTS": 0x0008,
            "NO_FRAGMENTS": 0x0010, "ALWAYS_FRAGMENTS": 0x0020, "DUPLICATES": 0x0040, "EXPORTABLE": 0x0080,
            "UNCOMPRESSED_XATTRS": 0x0100, "NO_XATTRS": 0x0200, "COMPRESSOR_OPTIONS": 0x0400,
            "UNCOMPRESSED_IDS": 0x0800}
SQ_TYPE = {"dir": 1, "file": 2, "symlink": 3, "blockdev": 4, "chardev": 5, "fifo": 6, "socket": 7}
SQ_XPREFIX = {"user.": 0, "trusted.": 1, "security.": 2}
SQ_INVALID = 0xFFFFFFFFFFFFFFFF
META = 8192


def adler32(data: bytes) -> int:
    a, b = 1, 0
    for k in range(0, len(data), 5552):
        for c in data[k:k + 5552]:
            a += c
            b += a
        a %= 65521
        b %= 65521
    return (b << 16) | a


def zlib_stream(data: bytes) -> bytes:
    return b"\x78\x01" + deflate(data, window=32768) + struct.pack(">I", adler32(data))


def sq_dev(major: int, minor: int) -> int:
    """new_encode_dev(): what the kernel's squashfs reader decodes with new_decode_dev()."""
    return (minor & 0xFF) | (major << 8) | ((minor & ~0xFF) << 12)


class MetaWriter:
    """Metadata blocks written as they fill, so a position (start of the block holding it, offset in the
    uncompressed block) is final as soon as it is taken, as in mksquashfs."""

    def __init__(self, sq: "SquashFS", flag: str) -> None:
        self.sq, self.flag = sq, flag
        self.out, self.buf = bytearray(), bytearray()

    def pos(self) -> Tuple[int, int]:
        return len(self.out), len(self.buf)

    def add(self, data: bytes) -> None:
        self.buf += data
        while len(self.buf) >= META:
            self.out += self.sq.meta(bytes(self.buf[:META]), self.flag)
            del self.buf[:META]

    def finish(self) -> bytes:
        if self.buf:
            self.out += self.sq.meta(bytes(self.buf), self.flag)
            self.buf = bytearray()
        return bytes(self.out)


class SquashFS:
    def __init__(self, cfg: Dict) -> None:
        self.cfg = cfg
        self.bs = cfg["block_size"]
        self.comp = cfg["compression"]
        self.flags = cfg["flags"]
        self.f = sum(SQ_FLAGS[x] for x in self.flags)
        self.out = bytearray(96)
        self.frag_buf = bytearray()
        self.frags: List[Tuple[int, int]] = []  # (start, size word)
        self.stats = {"compressed_blocks": 0, "stored_blocks": 0, "sparse_blocks": 0}

    def compress(self, data: bytes) -> Optional[bytes]:
        if self.comp == "gzip":
            return zlib_stream(data)
        if data.count(data[:1]) == len(data) and len(data) > 4:  # one byte repeated: a zstd RLE block
            return (struct.pack("<I", 0xFD2FB528) + bytes([0x20 | (2 << 6) if len(data) >= 65536 + 256 else 0x20 | (1 << 6)])
                    + (struct.pack("<I", len(data)) if len(data) >= 65536 + 256 else struct.pack("<H", len(data) - 256))
                    + (1 | (1 << 1) | (len(data) << 3)).to_bytes(3, "little") + data[:1])
        return None

    def data_block(self, blk: bytes, flag_uncompressed: str) -> Tuple[bytes, int]:
        c = None if flag_uncompressed in self.flags else self.compress(blk)
        if c is not None and len(c) < len(blk):
            self.stats["compressed_blocks"] += 1
            return c, len(c)
        self.stats["stored_blocks"] += 1
        return blk, len(blk) | (1 << 24)

    def flush_fragment(self) -> None:
        if self.frag_buf:
            data, word = self.data_block(bytes(self.frag_buf), "UNCOMPRESSED_FRAGMENTS")
            self.frags.append((len(self.out), word))
            self.out += data
            self.frag_buf = bytearray()

    def meta(self, data: bytes, flag: str) -> bytes:
        """data as a sequence of metadata blocks."""
        out = bytearray()
        for k in range(0, len(data), META):
            blk = data[k:k + META]
            c = None if flag in self.flags else self.compress(blk)
            if c is not None and len(c) < len(blk):
                out += struct.pack("<H", len(c)) + c
            else:
                out += struct.pack("<H", len(blk) | 0x8000) + blk
        return bytes(out)

    def table(self, data: bytes, flag: str) -> Tuple[bytes, List[int]]:
        """A table of fixed-size records: metadata blocks, plus the offsets of each block (for the index)."""
        out, starts = bytearray(), []
        for k in range(0, len(data), META):
            starts.append(len(out))
            out += self.meta(data[k:k + META], flag)
        return bytes(out), starts

    def build(self, tree: List[Dict]) -> Dict:
        tree = full_tree(tree)
        nodes = {"": {"path": "/", "type": "dir", "mode": 0o755, "uid": 0, "gid": 0, "mtime": T0}}
        kids: Dict[str, List[Tuple[str, str]]] = {"": []}
        for e in tree:
            p = e["path"].rstrip("/")
            parent, name = p.rsplit("/", 1) if "/" in p else ("", p)
            kids[parent].append((name, p))
            if e["type"] == "dir":
                kids[p] = []
            nodes[p] = e
        real = {p: (nodes[p]["target"] if nodes[p]["type"] == "hardlink" else p) for p in nodes}
        links: Dict[str, int] = {}
        for p in nodes:
            links[real[p]] = links.get(real[p], 0) + 1
        # ids and xattr sets
        ids: List[int] = []
        for p, e in nodes.items():
            if e["type"] != "hardlink":
                for v in (e["uid"], e["gid"]):
                    if v not in ids:
                        ids.append(v)
        xsets: List[str] = []
        for p, e in nodes.items():
            if e.get("xattrs") and "NO_XATTRS" not in self.flags:
                k = json.dumps(e["xattrs"], sort_keys=True)
                if k not in xsets:
                    xsets.append(k)
        # inode numbers: children before their directory, root last (as mksquashfs numbers them)
        number: Dict[str, int] = {}

        def visit(d: str) -> None:
            for name, p in sorted(kids[d], key=lambda x: x[0].encode()):
                if nodes[p]["type"] == "dir":
                    visit(p)
                elif nodes[p]["type"] != "hardlink" and p not in number:
                    number[p] = len(number) + 1
            number[d] = len(number) + 1

        visit("")
        for p in nodes:
            if nodes[p]["type"] == "hardlink":
                number[p] = number[real[p]]
        n_inodes = len(set(number.values()))
        # data: file contents in path order, tails packed into fragments
        fdata: Dict[str, Dict] = {}
        for p in sorted(nodes, key=lambda x: x.encode()):
            e = nodes[p]
            if e["type"] != "file":
                continue
            content = expand(e["content"])
            nblocks = len(content) // self.bs
            tail = content[nblocks * self.bs:]
            if "NO_FRAGMENTS" in self.flags and tail:
                nblocks += 1
                tail = b""
            start, sizes, sparse = len(self.out), [], 0
            for k in range(nblocks):
                blk = content[k * self.bs:(k + 1) * self.bs]
                if blk == bytes(len(blk)) and len(blk) == self.bs:
                    sizes.append(0)
                    sparse += self.bs
                    self.stats["sparse_blocks"] += 1
                    continue
                data, word = self.data_block(blk, "UNCOMPRESSED_DATA")
                self.out += data
                sizes.append(word)
            frag = (0xFFFFFFFF, 0)
            if tail:
                if len(self.frag_buf) + len(tail) > self.bs:
                    self.flush_fragment()
                frag = (len(self.frags), len(self.frag_buf))
                self.frag_buf += tail
            fdata[p] = {"start": start, "sizes": sizes, "frag": frag, "size": len(content), "sparse": sparse,
                        "content": content}
        self.flush_fragment()
        # inodes and directories, children first
        itab, dtab = MetaWriter(self, "UNCOMPRESSED_INODES"), MetaWriter(self, "UNCOMPRESSED_INODES")
        ref: Dict[str, Tuple[int, int]] = {}
        records: List[Dict] = []

        def write_inode(p: str) -> None:
            e = nodes[p]
            kind = e["type"]
            xs = e.get("xattrs") if "NO_XATTRS" not in self.flags else None
            xi = xsets.index(json.dumps(xs, sort_keys=True)) if xs else 0xFFFFFFFF
            nl = links[p]
            ext = False
            if kind == "dir":
                sub = sum(1 for _, c in kids[p] if nodes[c]["type"] == "dir")
                nl = 2 + sub
                listing = self.dir_listing(p, kids, nodes, real, number, ref)
                blk, off = dtab.pos()
                dtab.add(listing)
                parent = number[p.rsplit("/", 1)[0] if "/" in p else ""] if p else n_inodes + 1
                if xs or len(listing) + 3 > 0xFFFF:
                    ext = True
                    body = struct.pack("<IIIIHHI", nl, len(listing) + 3, blk, parent, 0, off, xi)
                else:
                    body = struct.pack("<IIHHI", blk, nl, len(listing) + 3, off, parent)
            elif kind == "file":
                d = fdata[p]
                if nl > 1 or xs or d["start"] > 0xFFFFFFFF:
                    ext = True
                    body = struct.pack("<QQQIIII", d["start"], d["size"], d["sparse"], nl, d["frag"][0], d["frag"][1], xi)
                else:
                    body = struct.pack("<IIII", d["start"], d["frag"][0], d["frag"][1], d["size"])
                body += b"".join(struct.pack("<I", s) for s in d["sizes"])
            elif kind == "symlink":
                t = e["target"].encode()
                ext = bool(xs)
                body = struct.pack("<II", nl, len(t)) + t + (struct.pack("<I", xi) if ext else b"")
            elif kind in ("chardev", "blockdev"):
                ext = bool(xs)
                body = struct.pack("<II", nl, sq_dev(e["major"], e["minor"])) + (struct.pack("<I", xi) if ext else b"")
            else:
                ext = bool(xs)
                body = struct.pack("<I", nl) + (struct.pack("<I", xi) if ext else b"")
            itype = SQ_TYPE[kind] + (7 if ext else 0)
            blk, off = itab.pos()
            ref[p] = (blk, off)
            head = struct.pack("<HHHHII", itype, e["mode"], ids.index(e["uid"]), ids.index(e["gid"]), e["mtime"],
                               number[p])
            itab.add(head + body)
            rec: Dict[str, Any] = {"path": "/" if p == "" else p + ("/" if kind == "dir" else ""), "type": kind,
                                   "inode": number[p], "inode_type": itype, "mode": e["mode"], "uid": e["uid"],
                                   "gid": e["gid"], "mtime": e["mtime"], "links": nl}
            if kind == "file":
                d = fdata[p]
                rec.update(size=d["size"], sha256=sha256(d["content"]), blocks=len(d["sizes"]),
                           sparse_blocks=d["sizes"].count(0), fragment=d["frag"][0] != 0xFFFFFFFF)
            if kind == "symlink":
                rec["target"] = e["target"]
            if kind in ("chardev", "blockdev"):
                rec.update(major=e["major"], minor=e["minor"])
            if xs:
                rec["xattrs"] = xs
            records.append(rec)

        def walk(d: str) -> None:
            for name, p in sorted(kids[d], key=lambda x: x[0].encode()):
                if nodes[p]["type"] == "dir":
                    walk(p)
                elif nodes[p]["type"] != "hardlink" and p not in ref:
                    write_inode(p)
            write_inode(d)

        walk("")
        for p in nodes:
            if nodes[p]["type"] == "hardlink":
                records.append({"path": nodes[p]["path"], "type": "hardlink", "target": real[p], "inode": number[p]})
        inode_table_start = len(self.out)
        self.out += itab.finish()
        dir_table_start = len(self.out)
        self.out += dtab.finish()
        root_ref = (ref[""][0] << 16) | ref[""][1]
        sb_tables: Dict[str, int] = {}
        if self.frags:
            fr = b"".join(struct.pack("<QII", s, w, 0) for s, w in self.frags)
            fb, fs = self.table(fr, "UNCOMPRESSED_FRAGMENTS")
            base = len(self.out)
            self.out += fb
            sb_tables["fragment"] = len(self.out)
            self.out += b"".join(struct.pack("<Q", base + s) for s in fs)
        else:
            sb_tables["fragment"] = SQ_INVALID
        if "EXPORTABLE" in self.flags:
            inv = {}
            for p, (b, o) in ref.items():
                inv[number[p]] = (b << 16) | o
            lk = b"".join(struct.pack("<Q", inv[i]) for i in range(1, n_inodes + 1))
            lb, ls = self.table(lk, "UNCOMPRESSED_INODES")
            base = len(self.out)
            self.out += lb
            sb_tables["lookup"] = len(self.out)
            self.out += b"".join(struct.pack("<Q", base + s) for s in ls)
        else:
            sb_tables["lookup"] = SQ_INVALID
        idb, idst = self.table(b"".join(struct.pack("<I", i) for i in ids), "UNCOMPRESSED_IDS")
        base = len(self.out)
        self.out += idb
        sb_tables["id"] = len(self.out)
        self.out += b"".join(struct.pack("<Q", base + s) for s in idst)
        if xsets:
            kv, xrefs = bytearray(), []
            for k in xsets:
                xs = json.loads(k)
                xrefs.append(((len(kv) // META) , len(kv) % META, len(xs),
                              sum(len(n) + 1 for n in xs)))
                for name in sorted(xs):
                    pre = next(x for x in SQ_XPREFIX if name.startswith(x))
                    nm = name[len(pre):].encode()
                    val = xs[name].encode()
                    kv += struct.pack("<HH", SQ_XPREFIX[pre], len(nm)) + nm + struct.pack("<I", len(val)) + val
            kvb, kvs = self.table(bytes(kv), "UNCOMPRESSED_XATTRS")
            xattr_table_start = len(self.out)
            self.out += kvb
            ids_raw = b"".join(struct.pack("<QII", (kvs[b] << 16) | o, c, s) for b, o, c, s in xrefs)
            xb, xst = self.table(ids_raw, "UNCOMPRESSED_XATTRS")
            base = len(self.out)
            self.out += xb
            sb_tables["xattr"] = len(self.out)
            self.out += struct.pack("<QII", xattr_table_start, len(xsets), 0)
            self.out += b"".join(struct.pack("<Q", base + s) for s in xst)
        else:
            sb_tables["xattr"] = SQ_INVALID
        bytes_used = len(self.out)
        self.out += bytes((-len(self.out)) % 4096)
        struct.pack_into("<IIIIIHHHHHHQQQQQQQQ", self.out, 0, 0x73717368, n_inodes, T0, self.bs, len(self.frags),
                         SQ_COMP[self.comp], self.bs.bit_length() - 1, self.f, len(ids), 4, 0, root_ref, bytes_used,
                         sb_tables["id"], sb_tables["xattr"], inode_table_start, dir_table_start,
                         sb_tables["fragment"], sb_tables["lookup"])
        return {"compression": self.comp, "block_size": self.bs, "flags": self.flags, "inodes": n_inodes,
                "fragments": len(self.frags), "ids": ids, "bytes_used": bytes_used, "xattr_sets": len(xsets),
                **self.stats, "entries": sorted(records, key=lambda r: r["path"])}

    def dir_listing(self, d: str, kids, nodes, real, number, ref) -> bytes:
        """Entries sorted by name, in runs that share an inode-table block and stay within 32767 of
        the run's base inode number, at most 256 per run."""
        ents = sorted(kids[d], key=lambda x: x[0].encode())
        out = bytearray()
        k = 0
        while k < len(ents):
            blk = ref[real[ents[k][1]]][0]
            base = number[ents[k][1]]
            group = []
            while k < len(ents) and len(group) < 256 and ref[real[ents[k][1]]][0] == blk \
                    and abs(number[ents[k][1]] - base) <= 32767:
                group.append(ents[k])
                k += 1
            out += struct.pack("<III", len(group) - 1, blk, base)
            for name, p in group:
                t = nodes[real[p]]["type"]
                nm = name.encode()
                out += struct.pack("<HhHH", ref[real[p]][1], number[p] - base, SQ_TYPE[t], len(nm) - 1) + nm
        return bytes(out)


# ================================================================ ISO 9660 (ECMA-119), Joliet, Rock Ridge, El Torito

ISO_D_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
RRIP_ID = b"RRIP_1991A"
RRIP_DES = b"THE ROCK RIDGE INTERCHANGE PROTOCOL PROVIDES SUPPORT FOR POSIX FILE SYSTEM SEMANTICS"
RRIP_SRC = (b"PLEASE CONTACT DISC PUBLISHER FOR SPECIFICATION SOURCE.  SEE PUBLISHER IDENTIFIER IN PRIMARY "
            b"VOLUME DESCRIPTOR FOR CONTACT INFORMATION.")


def both16(v: int) -> bytes:
    return struct.pack("<H", v) + struct.pack(">H", v)


def both32(v: int) -> bytes:
    return struct.pack("<I", v) + struct.pack(">I", v)


def iso_date7(t: int) -> bytes:
    d = datetime.datetime.fromtimestamp(t, datetime.timezone.utc)
    return bytes([d.year - 1900, d.month, d.day, d.hour, d.minute, d.second, 0])


def iso_date17(t: Optional[int]) -> bytes:
    if t is None:
        return b"0" * 16 + b"\0"
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y%m%d%H%M%S00").encode() + b"\0"


def susp(sig: bytes, data: bytes) -> bytes:
    return sig + bytes([4 + len(data), 1]) + data


def rr_sl(target: str) -> bytes:
    comps = bytearray()
    parts = target.split("/")
    if target.startswith("/"):
        comps += b"\x08\x00"
        parts = parts[1:]
    for p in parts:
        if p == ".":
            comps += b"\x02\x00"
        elif p == "..":
            comps += b"\x04\x00"
        else:
            comps += bytes([0, len(p.encode())]) + p.encode()
    return susp(b"SL", b"\0" + bytes(comps))


class ISO9660:
    """Primary tree with Rock Ridge (RRIP 1.10, as genisoimage -R writes), a Joliet tree, El Torito with a
    BIOS no-emulation entry and an EFI section, and an isohybrid-style MBR in the system area."""

    def __init__(self, cfg: Dict, images: Dict[str, bytes]) -> None:
        self.cfg = cfg
        self.images = images

    def content(self, e: Dict) -> bytes:
        c = e["content"]
        if "image" in c:
            return self.images[c["image"]]
        if "boot_catalog" in c:
            return bytes(2048)  # filled in once the extents are known
        return expand(c)

    @staticmethod
    def iso_name(name: str, is_dir: bool, taken: set) -> str:
        up = name.upper()
        if is_dir:
            base, ext = up, ""
        else:
            base, dot, ext = up.rpartition(".")
            if not dot:
                base, ext = up, ""
        clean = lambda s: "".join(c if c in ISO_D_CHARS else "_" for c in s)  # noqa: E731
        base, ext = clean(base)[:8] or "_", clean(ext)[:3]
        n = 0
        while True:
            b = base if n == 0 else base[:8 - len(str(n)) - 1] + "_" + str(n)
            ident = b if is_dir else f"{b}.{ext};1"
            if ident not in taken:
                taken.add(ident)
                return ident
            n += 1

    @staticmethod
    def iso_key(ident: str) -> Tuple[bytes, bytes]:
        name = ident.split(";")[0]
        base, _, ext = name.partition(".")
        return base.ljust(31).encode(), ext.ljust(31).encode()

    def build(self) -> Tuple[bytes, Dict]:
        cfg = self.cfg
        tree = full_tree(cfg["tree"])
        nodes: Dict[str, Dict] = {"": {"path": "/", "type": "dir", "mode": 0o755, "uid": 0, "gid": 0, "mtime": T0,
                                       "children": [], "name": ""}}
        for e in tree:
            p = e["path"].rstrip("/")
            parent, _, name = p.rpartition("/")
            n = dict(e, name=name, children=[])
            nodes[p] = n
            nodes[parent]["children"].append(n)
        for n in nodes.values():
            n["nlink"] = 2 + sum(c["type"] == "dir" for c in n["children"]) if n["type"] == "dir" else 1
        for n in nodes.values():
            if n["type"] == "hardlink":
                t = nodes[n["target"]]
                t["nlink"] += 1
                n["link_of"] = t
        # names
        for n in nodes.values():
            if n["type"] != "dir":
                continue
            taken: set = set()
            for c in sorted(n["children"], key=lambda c: c["name"].encode()):
                c["iso"] = self.iso_name(c["name"], c["type"] == "dir", taken)
                j = c["name"][:64]
                c["joliet"] = j if c["type"] == "dir" else j + ";1"
            n["iso_children"] = sorted(n["children"], key=lambda c: self.iso_key(c["iso"]))
            n["joliet_children"] = sorted([c for c in n["children"] if c["type"] != "symlink"],
                                          key=lambda c: c["joliet"].encode("utf-16-be"))
        dirs = [n for n in nodes.values() if n["type"] == "dir"]
        # directory numbering for the path tables: by level, then parent number, then identifier
        def number(key: str) -> List[Dict]:
            order = [nodes[""]]
            nodes[""]["num_" + key] = 1
            k = 0
            while k < len(order):
                d = order[k]
                for c in d[key + "_children"]:
                    if c["type"] == "dir":
                        c["parent_" + key] = d
                        order.append(c)
                        c["num_" + key] = len(order)
                k += 1
            nodes[""]["parent_" + key] = nodes[""]
            return order
        iso_order, joliet_order = number("iso"), number("joliet")

        # Rock Ridge fields per record; what does not fit in 254 bytes goes to a continuation area
        def rr_fields(n: Dict, kind: str) -> List[bytes]:
            src = n["link_of"] if n["type"] == "hardlink" else n
            typ = {"dir": 0o040000, "file": 0o100000, "symlink": 0o120000}[src["type"]]
            f = []
            if kind == "root.":
                f.append(susp(b"SP", b"\xBE\xEF\x00"))
            f.append(susp(b"PX", both32(typ | src["mode"]) + both32(src["nlink"]) + both32(src["uid"])
                          + both32(src["gid"])))
            f.append(susp(b"TF", b"\x0E" + iso_date7(src["mtime"]) * 3))
            if kind == "entry":
                f.append(susp(b"NM", b"\0" + n["name"].encode()))
                if src["type"] == "symlink":
                    f.append(rr_sl(src["target"]))
            if kind == "root.":
                f.append(susp(b"ER", bytes([len(RRIP_ID), len(RRIP_DES), len(RRIP_SRC), 1]) + RRIP_ID + RRIP_DES
                              + RRIP_SRC))
            return f

        ce_chunks: List[bytes] = []

        def split_susp(fields: List[bytes], fi_len: int) -> Tuple[List[bytes], Optional[int]]:
            room = 254 - (33 + fi_len + (1 - fi_len % 2))
            if sum(map(len, fields)) <= room:
                return fields, None
            inline: List[bytes] = []
            k = 0
            while k < len(fields) and sum(map(len, inline)) + len(fields[k]) + 28 <= room:
                inline.append(fields[k])
                k += 1
            ce_chunks.append(b"".join(fields[k:]))
            return inline, len(ce_chunks) - 1

        recs: Dict[int, List] = {}  # id(dir) -> [(ident bytes, target node, flags, inline fields, ce index)]
        for d in dirs:
            lst = []
            for ident, tgt, kind in ((b"\0", d, "root." if d is nodes[""] else "dot"),
                                     (b"\1", d.get("parent_iso", d), "dot")):
                inl, ce = split_susp(rr_fields(tgt if ident == b"\1" else d, kind), 1)
                lst.append((ident, tgt, inl, ce))
            for c in d["iso_children"]:
                fi = c["iso"].encode()
                inl, ce = split_susp(rr_fields(c, "entry"), len(fi))
                lst.append((fi, c, inl, ce))
            recs[id(d)] = lst
        jrecs: Dict[int, List] = {}
        for d in dirs:
            jrecs[id(d)] = [(b"\0", d), (b"\1", d.get("parent_joliet", d))] + [
                (c["joliet"].encode("utf-16-be"), c) for c in d["joliet_children"]]

        # layout: 0-15 system area, 16 PVD, 17 El Torito boot record, 18 Joliet SVD, 19 terminator,
        # 20 boot catalog, 21-24 path tables (L, M, Joliet L, Joliet M), directories (each primary one followed
        # by its continuation areas), then file data
        def pt_size(order: List[Dict], key: str) -> int:
            return sum(8 + L + L % 2 for L in (1 if d is nodes[""] else len(d[key].encode("utf-16-be" if key == "joliet" else "ascii"))
                                                  for d in order))
        pts, jpts = pt_size(iso_order, "iso"), pt_size(joliet_order, "joliet")
        check_size = max(pts, jpts)
        assert check_size <= 2048
        lba = 25
        ce_loc: Dict[int, Tuple[int, int]] = {}
        ce_sectors = 0

        def rec_len(fi_len: int, inl: List[bytes]) -> int:
            n = 33 + fi_len + (1 - fi_len % 2) + sum(map(len, inl))
            return n + n % 2

        def place_dirs(order: List[Dict], key: str, lst: Dict[int, List], start: int) -> int:
            for d in order:
                used, size = 0, 0
                for r in lst[id(d)]:
                    ln = rec_len(len(r[0]), r[2] if key == "iso" else []) + (28 if key == "iso" and r[3] is not None else 0)
                    if used + ln > 2048:
                        size += 2048
                        used = 0
                    used += ln
                size += 2048
                d["extent_" + key], d["size_" + key] = start, size
                start += size // 2048
                # continuation areas follow their directory's extent, outside its size, as mkisofs places them
                ces = [r[3] for r in lst[id(d)] if key == "iso" and r[3] is not None]
                off = 0
                if ces:
                    for ce in ces:
                        if off + len(ce_chunks[ce]) > 2048:
                            start, off = start + 1, 0
                        ce_loc[ce] = (start, off)
                        off += len(ce_chunks[ce])
                    start += 1
            return start

        lba = place_dirs(iso_order, "iso", recs, lba)
        lba = place_dirs(joliet_order, "joliet", jrecs, lba)
        files: List[Dict] = []
        for e in tree:
            n = nodes[e["path"].rstrip("/")]
            if n["type"] != "file":
                continue
            n["data"] = self.content(n)
            if "boot_catalog" in n["content"]:
                n["extent"] = 20
            elif n["data"]:
                n["extent"] = lba
                lba += (len(n["data"]) + 2047) // 2048
            else:
                n["extent"] = 0
            files.append(n)
        total = lba
        img = bytearray(total * 2048)

        def put(sector: int, data: bytes, off: int = 0) -> None:
            img[sector * 2048 + off:sector * 2048 + off + len(data)] = data

        def extent_size(n: Dict, key: str) -> Tuple[int, int]:
            src = n["link_of"] if n["type"] == "hardlink" else n
            if src["type"] == "dir":
                return src["extent_" + key], src["size_" + key]
            if src["type"] == "symlink":
                return 0, 0
            return src["extent"], len(src["data"])

        def record(fi: bytes, n: Dict, key: str, sus: bytes) -> bytes:
            ext, size = extent_size(n, key)
            src = n["link_of"] if n["type"] == "hardlink" else n
            body = (bytes([0]) + both32(ext) + both32(size) + iso_date7(src["mtime"])
                    + bytes([2 if src["type"] == "dir" else 0, 0, 0]) + both16(1) + bytes([len(fi)]) + fi
                    + (b"\0" if len(fi) % 2 == 0 else b"") + sus)
            if (len(body) + 1) % 2:
                body += b"\0"
            assert len(body) + 1 <= 255
            return bytes([len(body) + 1]) + body

        def write_dirs(order: List[Dict], key: str, lst: Dict[int, List]) -> None:
            for d in order:
                pos, sector = 0, d["extent_" + key]
                for r in lst[id(d)]:
                    if key == "iso":
                        fi, tgt, inl, ce = r
                        sus = b"".join(inl)
                        if ce is not None:
                            cl, co = ce_loc[ce]
                            sus += susp(b"CE", both32(cl) + both32(co) + both32(len(ce_chunks[ce])))
                    else:
                        fi, tgt = r
                        sus = b""
                    rec = record(fi, tgt, key, sus)
                    if pos + len(rec) > 2048:
                        sector, pos = sector + 1, 0
                    put(sector, rec, pos)
                    pos += len(rec)

        write_dirs(iso_order, "iso", recs)
        write_dirs(joliet_order, "joliet", jrecs)
        for k, ch in enumerate(ce_chunks):
            put(ce_loc[k][0], ch, ce_loc[k][1])

        def path_table(order: List[Dict], key: str, big: bool) -> bytes:
            out = bytearray()
            for d in order:
                ident = b"\0" if d is nodes[""] else d[key].encode("utf-16-be" if key == "joliet" else "ascii")
                out += bytes([len(ident), 0]) + struct.pack(">IH" if big else "<IH", d["extent_" + key],
                                                             d["parent_" + key]["num_" + key]) + ident
                if len(ident) % 2:
                    out += b"\0"
            return bytes(out)

        put(21, path_table(iso_order, "iso", False))
        put(22, path_table(iso_order, "iso", True))
        put(23, path_table(joliet_order, "joliet", False))
        put(24, path_table(joliet_order, "joliet", True))

        root = nodes[""]

        def vd(vtype: int, key: str) -> bytes:
            j = key == "joliet"
            def s(text: str, n: int) -> bytes:
                if j:
                    b = text.encode("utf-16-be")
                    return (b + " ".encode("utf-16-be") * n)[:n]
                return text.encode("ascii").ljust(n, b" ")
            pt = jpts if j else pts
            v = bytearray(2048)
            v[0:7] = bytes([vtype]) + b"CD001\x01"
            v[8:40] = s(cfg["system_id"], 32)
            v[40:72] = s(cfg["joliet_volume_id"] if j else cfg["volume_id"], 32)
            v[80:88] = both32(total)
            if j:
                v[88:91] = b"%/E"
            v[120:124] = both16(1)
            v[124:128] = both16(1)
            v[128:132] = both16(2048)
            v[132:140] = both32(pt)
            v[140:144] = struct.pack("<I", 23 if j else 21)
            v[148:152] = struct.pack(">I", 24 if j else 22)
            v[156:190] = record(b"\0", root, key, b"")
            v[190:318] = s(cfg["volume_id"] if not j else cfg["joliet_volume_id"], 128)
            v[318:446] = s(cfg["publisher"], 128)
            v[446:574] = s(cfg["preparer"], 128)
            v[574:702] = s(cfg["application"], 128)
            v[702:813] = (s("", 36) + b"\0") * 3 if j else b" " * 111
            v[813:830] = iso_date17(T0)
            v[830:847] = iso_date17(T0)
            v[847:864] = iso_date17(None)
            v[864:881] = iso_date17(None)
            v[881] = 1
            return bytes(v)

        put(16, vd(1, "iso"))
        br = bytearray(2048)
        br[0:7] = b"\x00CD001\x01"
        br[7:39] = b"EL TORITO SPECIFICATION".ljust(32, b"\0")
        br[71:75] = struct.pack("<I", 20)
        put(17, bytes(br))
        put(18, vd(2, "joliet"))
        put(19, b"\xFFCD001\x01")
        # El Torito catalog
        by_path = {n["path"].rstrip("/"): n for n in files}
        boot = cfg["boot"]
        val = bytearray(b"\x01\x00\x00\x00" + boot["catalog_id"].encode().ljust(24, b"\0") + b"\0\0\x55\xAA")
        val[28:30] = struct.pack("<H", (-sum(struct.unpack("<16H", bytes(val)))) & 0xFFFF)
        cat = bytearray(val)
        entries = []
        bios, efi = by_path[boot["bios"]], by_path[boot["efi"]]
        bios_count = boot["bios_load_sectors"]
        cat += struct.pack("<BBHBBHI", 0x88, 0, 0, 0, 0, bios_count, bios["extent"]) + bytes(20)
        entries.append({"section": "default", "platform": 0, "bootable": True, "media": "no-emulation",
                        "load_rba": bios["extent"], "sector_count": bios_count, "file": boot["bios"]})
        cat += struct.pack("<BBH", 0x91, 0xEF, 1) + b"UEFI".ljust(28, b"\0")
        efi_count = len(efi["data"]) // 512
        cat += struct.pack("<BBHBBHI", 0x88, 0, 0, 0, 0, efi_count, efi["extent"]) + bytes(20)
        entries.append({"section": 1, "platform": 0xEF, "bootable": True, "media": "no-emulation",
                        "load_rba": efi["extent"], "sector_count": efi_count, "file": boot["efi"]})
        catn = by_path[boot["catalog"]]
        catn["data"] = bytes(cat).ljust(2048, b"\0")
        for n in files:
            put(n["extent"], n["data"])
        # isohybrid-style MBR: partition 1 the whole image (type 0x17), partition 2 the EFI image (0xEF)
        mbr = bytearray(512)
        mbr[440:444] = struct.pack("<I", cfg["mbr_signature"])
        parts = [(1, True, 0x17, 0, total * 4, "image"), (2, False, 0xEF, efi["extent"] * 4, len(efi["data"]) // 512,
                                                         boot["efi"])]
        for k, (num, act, typ, start, count, _) in enumerate(parts):
            mbr[446 + 16 * k:462 + 16 * k] = mbr_entry(act, typ, start, count)
        mbr[510:512] = b"\x55\xAA"
        img[0:512] = mbr

        entries_m = []
        for e in tree:
            n = nodes[e["path"].rstrip("/")]
            src = n["link_of"] if n["type"] == "hardlink" else n
            parent = nodes[n["path"].rstrip("/").rpartition("/")[0]]
            def chain(x: Dict, key: str) -> str:
                parts_ = []
                while x is not nodes[""]:
                    parts_.append(x[key])
                    x = nodes[x["path"].rstrip("/").rpartition("/")[0]]
                return "/".join(reversed(parts_))
            m = {"path": n["path"], "type": n["type"], "iso_path": chain(n, "iso"),
                 "joliet_path": chain(n, "joliet") if n["type"] != "symlink" else None}
            if n["type"] == "hardlink":
                m["target"] = n["target"]
            else:
                m.update(mode=n["mode"], uid=n["uid"], gid=n["gid"], mtime=n["mtime"], nlink=n["nlink"])
            ext, size = extent_size(n, "iso")
            m.update(extent=ext, size=size)
            if src["type"] == "file":
                m["sha256"] = sha256(src["data"])
            if n["type"] == "symlink":
                m["target"] = n["target"]
            idx = [r for r in recs[id(parent)] if r[1] is n]
            m["rr_continuation"] = idx[0][3] is not None
            entries_m.append(m)
        det = {"sectors": total, "volume_id": cfg["volume_id"], "joliet_volume_id": cfg["joliet_volume_id"],
               "system_id": cfg["system_id"], "volume_set_id": cfg["volume_id"],
               "joliet_volume_set_id": cfg["joliet_volume_id"], "publisher": cfg["publisher"],
               "preparer": cfg["preparer"], "application": cfg["application"],
               "volume_created": iso_date17(T0)[:16].decode(), "path_table_size": pts, "joliet_path_table_size": jpts,
               "root_extent": root["extent_iso"], "joliet_root_extent": root["extent_joliet"],
               "rock_ridge": RRIP_ID.decode(), "continuation_sectors": len({loc[0] for loc in ce_loc.values()}),
               "continuation_areas": len(ce_chunks),
               "boot_catalog": {"lba": 20, "path": boot["catalog"], "id": boot["catalog_id"], "entries": entries},
               "mbr": {"signature": cfg["mbr_signature"],
                       "partitions": [{"number": p[0], "active": p[1], "type": p[2], "start": p[3], "sectors": p[4],
                                       "holds": p[5]} for p in parts]},
               "entries": entries_m}
        return bytes(img), det


# ================================================================ partition tables

def guid_le(s: str) -> bytes:
    return uuid.UUID(s).bytes_le


def chs(lba: int) -> bytes:
    heads, spt = 255, 63
    c, rem = divmod(lba, heads * spt)
    if c > 1023:
        return bytes([254, 0xFF, 0xFF])
    h, s = divmod(rem, spt)
    return bytes([h, ((c >> 2) & 0xC0) | (s + 1), c & 0xFF])


def mbr_entry(boot: bool, ptype: int, start: int, count: int, base: int = 0) -> bytes:
    """A partition entry; LBAs are relative to base (an EBR's), CHS fields are absolute, as fdisk writes them."""
    return (bytes([0x80 if boot else 0]) + chs(base + start) + bytes([ptype]) + chs(base + start + count - 1)
            + struct.pack("<II", start, count))


def build_gpt(disk: Dict, contents: Dict[str, bytes]) -> Tuple[bytes, Dict]:
    ss, n = disk["sector_size"], disk["sectors"]
    img = bytearray(ss * n)
    ent_secs = 128 * 128 // ss
    first_usable, last_usable = 2 + ent_secs, n - 2 - ent_secs
    pm = bytearray(512)
    pm[446:462] = bytes([0, 0, 2, 0, 0xEE, 0xFF, 0xFF, 0xFF]) + struct.pack("<II", 1, min(n - 1, 0xFFFFFFFF))
    pm[510:512] = b"\x55\xAA"
    img[0:512] = pm
    entries = bytearray(128 * 128)
    parts = []
    for p in disk["partitions"]:
        assert first_usable <= p["start"] and p["start"] + p["sectors"] - 1 <= last_usable
        k = p["number"] - 1
        name = p["name"].encode("utf-16-le")
        assert len(name) <= 72
        pguid = f"{SPEC['part_guid_pattern']}{(int(disk['disk_guid'][-2:], 16) << 8) + p['number']:012X}"
        struct.pack_into("<16s16sQQQ72s", entries, 128 * k, guid_le(SPEC["types"][p["type"]]), guid_le(pguid),
                         p["start"], p["start"] + p["sectors"] - 1, p.get("attributes", 0), name)
        data = b""
        if "content" in p:
            data = contents[p["content"]] if isinstance(p["content"], str) else expand(p["content"])
            assert len(data) <= p["sectors"] * ss
            img[p["start"] * ss:p["start"] * ss + len(data)] = data
        parts.append({"number": p["number"], "name": p["name"], "type": p["type"], "type_guid": SPEC["types"][p["type"]],
                      "partition_guid": pguid, "first_lba": p["start"], "last_lba": p["start"] + p["sectors"] - 1,
                      "attributes": p.get("attributes", 0),
                      "content_sha256": sha256(bytes(img[p["start"] * ss:(p["start"] + p["sectors"]) * ss])),
                      "content_id": p["content"] if isinstance(p.get("content"), str) else None})
    ecrc = binascii.crc32(entries)

    def header(cur: int, backup: int, elba: int) -> bytes:
        h = bytearray(92)
        struct.pack_into("<8sIIIIQQQQ16sQIII", h, 0, b"EFI PART", 0x00010000, 92, 0, 0, cur, backup, first_usable,
                         last_usable, guid_le(disk["disk_guid"]), elba, 128, 128, ecrc)
        struct.pack_into("<I", h, 16, binascii.crc32(h))
        return bytes(h)

    primary = bytearray(header(1, n - 1, 2))
    if disk.get("corrupt_primary"):
        primary[56] ^= 0xFF  # first byte of the disk GUID, after the CRC was computed
    img[ss:ss + 92] = primary
    img[2 * ss:2 * ss + len(entries)] = entries
    belba = n - 1 - ent_secs
    img[belba * ss:belba * ss + len(entries)] = entries
    img[(n - 1) * ss:(n - 1) * ss + 92] = header(n - 1, 1, belba)
    return bytes(img), {"scheme": "gpt", "sector_size": ss, "sectors": n, "disk_guid": disk["disk_guid"],
                        "first_usable_lba": first_usable, "last_usable_lba": last_usable,
                        "primary_header_valid": not disk.get("corrupt_primary"), "partitions": parts}


def build_mbr(disk: Dict) -> Tuple[bytes, Dict]:
    ss, n = disk["sector_size"], disk["sectors"]
    img = bytearray(ss * n)
    mbr = bytearray(512)
    struct.pack_into("<I", mbr, 440, int(disk["disk_signature"], 16))
    prim = [p for p in disk["partitions"] if not p.get("logical")]
    logical = [p for p in disk["partitions"] if p.get("logical")]
    for k, p in enumerate(prim):
        mbr[446 + 16 * k:462 + 16 * k] = mbr_entry(p.get("bootable", False), p["type_id"], p["start"], p["sectors"])
    mbr[510:512] = b"\x55\xAA"
    img[0:512] = mbr
    ext = next(p for p in prim if p.get("extended"))
    ebrs = []
    for k, lp in enumerate(logical):
        ebr_lba = ext["start"] if k == 0 else lp["start"] - 64
        ebrs.append(ebr_lba)
    for k, lp in enumerate(logical):
        e = bytearray(512)
        e[446:462] = mbr_entry(False, lp["type_id"], lp["start"] - ebrs[k], lp["sectors"], ebrs[k])
        if k + 1 < len(logical):
            nxt = ebrs[k + 1]
            e[462:478] = mbr_entry(False, 0x05, nxt - ext["start"],
                                    logical[k + 1]["start"] + logical[k + 1]["sectors"] - nxt, ext["start"])
        e[510:512] = b"\x55\xAA"
        img[ebrs[k] * ss:ebrs[k] * ss + 512] = e
    parts = []
    for p in disk["partitions"]:
        if "content" in p:
            data = expand(p["content"])
            img[p["start"] * ss:p["start"] * ss + len(data)] = data
        rec = {"number": p["number"], "type_id": p["type_id"], "first_lba": p["start"], "sectors": p["sectors"],
               "bootable": p.get("bootable", False), "kind": "logical" if p.get("logical") else
               "extended" if p.get("extended") else "primary"}
        if not p.get("extended"):
            rec["content_sha256"] = sha256(bytes(img[p["start"] * ss:(p["start"] + p["sectors"]) * ss]))
        parts.append(rec)
    return bytes(img), {"scheme": "mbr", "sector_size": ss, "sectors": n, "disk_signature": disk["disk_signature"],
                        "ebr_lbas": ebrs, "partitions": parts}


# ================================================================ virtual disks

VHD_EPOCH = 946684800  # 2000-01-01T00:00:00Z


def vhd_geometry(total: int) -> Tuple[int, int, int]:
    total = min(total, 65535 * 16 * 255)
    if total >= 65535 * 16 * 63:
        spt, heads = 255, 16
        cth = total // spt
    else:
        spt = 17
        cth = total // spt
        heads = max(4, (cth + 1023) // 1024)
        if cth >= heads * 1024 or heads > 16:
            spt, heads = 31, 16
            cth = total // spt
        if cth >= heads * 1024:
            spt, heads = 63, 16
            cth = total // spt
    return cth // heads, heads, spt


def vhd_footer(size: int, dynamic: bool) -> bytes:
    c, h, s = vhd_geometry(size // 512)
    f = bytearray(512)
    struct.pack_into(">8sIIQI4sI4sQQHBBII16sB", f, 0, b"conectix", 2, 0x00010000,
                     512 if dynamic else 0xFFFFFFFFFFFFFFFF, T0 - VHD_EPOCH, b"crps", 0x000A0000, b"Wi2k", size, size,
                     c, h, s, 3 if dynamic else 2, 0, uuid.UUID("0d15ea5e-0000-4000-8000-00000000c0de").bytes, 0)
    struct.pack_into(">I", f, 64, (~sum(f)) & 0xFFFFFFFF)
    return bytes(f)


def build_vhd(disk: bytes, dynamic: bool) -> Tuple[bytes, Dict]:
    foot = vhd_footer(len(disk), dynamic)
    if not dynamic:
        return disk + foot, {"virtual_size": len(disk), "disk_type": "fixed", "geometry": list(vhd_geometry(len(disk) // 512))}
    bsize = 2 * 1024 * 1024
    nblocks = (len(disk) + bsize - 1) // bsize
    bat_off = 1536
    bat_len = (nblocks * 4 + 511) // 512 * 512
    dh = bytearray(1024)
    struct.pack_into(">8sQQIII", dh, 0, b"cxsparse", 0xFFFFFFFFFFFFFFFF, bat_off, 0x00010000, nblocks, bsize)
    struct.pack_into(">I", dh, 36, (~sum(dh)) & 0xFFFFFFFF)
    bat = [0xFFFFFFFF] * nblocks
    body = bytearray()
    pos = bat_off + bat_len
    alloc = []
    for b in range(nblocks):
        chunk = disk[b * bsize:(b + 1) * bsize]
        if chunk.count(0) == len(chunk):
            alloc.append(False)
            continue
        bat[b] = (pos + len(body)) // 512
        body += b"\xFF" * 512 + chunk
        alloc.append(True)
    batb = struct.pack(f">{nblocks}I", *bat).ljust(bat_len, b"\xFF")
    out = foot + bytes(dh) + batb + bytes(body) + foot
    return out, {"virtual_size": len(disk), "disk_type": "dynamic", "block_size": bsize, "bat_offset": bat_off,
                 "blocks_allocated": alloc, "geometry": list(vhd_geometry(len(disk) // 512))}


VHDX = {
    "bat": "2DC27766-F623-4200-9D64-115E9BFD4A08", "metadata": "8B7CA206-4790-4B9A-B8FE-575F050F886E",
    "file_parameters": "CAA16737-FA36-4D43-B3B6-33F0AA44E76B", "virtual_disk_size": "2FA54224-CD1B-4876-B211-5DBED83BF4B8",
    "page83": "BECA12AB-B2E6-4523-93EF-C309E000C746", "logical_sector": "8141BF1D-A96F-4709-BA47-F233A8FAAB5F",
    "physical_sector": "CDA348C7-445D-4471-9CC9-E9885251C556",
}
MB = 1 << 20


def build_vhdx(disk: bytes) -> Tuple[bytes, Dict]:
    bsize, lss, pss = MB, 512, 4096
    nblocks = (len(disk) + bsize - 1) // bsize
    chunk_ratio = (1 << 23) * lss // bsize
    n_bat = nblocks + (nblocks - 1) // chunk_ratio
    log_off, meta_off, bat_off, data_off = 1 * MB, 2 * MB, 3 * MB, 4 * MB
    img = bytearray(data_off)
    ident = b"vhdxfile" + "file-corpus disk-edge".encode("utf-16-le")
    img[0:len(ident)] = ident

    def header(seq: int) -> bytes:
        h = bytearray(4096)
        struct.pack_into("<4sIQ16s16s16sHHIQ", h, 0, b"head", 0, seq, guid_le("11111111-0000-4000-8000-000000000001"),
                         guid_le("11111111-0000-4000-8000-000000000002"), bytes(16), 0, 1, MB, log_off)
        struct.pack_into("<I", h, 4, crc32c(bytes(h)))
        return bytes(h)

    img[64 * 1024:68 * 1024] = header(1)
    img[128 * 1024:132 * 1024] = header(2)
    rt = bytearray(64 * 1024)
    struct.pack_into("<4sIII", rt, 0, b"regi", 0, 2, 0)
    struct.pack_into("<16sQII", rt, 16, guid_le(VHDX["bat"]), bat_off, MB, 1)
    struct.pack_into("<16sQII", rt, 48, guid_le(VHDX["metadata"]), meta_off, MB, 1)
    struct.pack_into("<I", rt, 4, crc32c(bytes(rt)))
    img[192 * 1024:256 * 1024] = rt
    img[256 * 1024:320 * 1024] = rt
    items = [("file_parameters", struct.pack("<II", bsize, 0), 0b100),
             ("virtual_disk_size", struct.pack("<Q", len(disk)), 0b110),
             ("page83", guid_le("22222222-0000-4000-8000-000000000083"), 0b110),
             ("logical_sector", struct.pack("<I", lss), 0b110),
             ("physical_sector", struct.pack("<I", pss), 0b110)]
    meta = bytearray(MB)
    struct.pack_into("<8sHH", meta, 0, b"metadata", 0, len(items))
    pos = 64 * 1024
    for k, (key, data, flags) in enumerate(items):
        struct.pack_into("<16sIII", meta, 32 + 32 * k, guid_le(VHDX[key]), pos, len(data), flags)
        meta[pos:pos + len(data)] = data
        pos += 64  # keep items 8-byte aligned, apart
    img += b"\0" * 0
    img = img[:meta_off] + meta + img[meta_off + MB:] if len(img) > meta_off + MB else img[:meta_off] + meta
    bat = [0] * n_bat
    blocks = bytearray()
    states = []
    for b in range(nblocks):
        chunk = disk[b * bsize:(b + 1) * bsize].ljust(bsize, b"\0")
        idx = b + b // chunk_ratio
        if chunk.count(0) == len(chunk):
            states.append("NOT_PRESENT")
            continue
        off = data_off + len(blocks)
        bat[idx] = off | 6  # PAYLOAD_BLOCK_FULLY_PRESENT
        blocks += chunk
        states.append("FULLY_PRESENT")
    batb = struct.pack(f"<{n_bat}Q", *bat).ljust(MB, b"\0")
    img = bytearray(img[:bat_off]) + batb
    assert len(img) == data_off
    img += blocks
    return bytes(img), {"virtual_size": len(disk), "block_size": bsize, "logical_sector_size": lss,
                        "physical_sector_size": pss, "chunk_ratio": chunk_ratio, "bat_entries": n_bat,
                        "block_states": states, "log_offset": log_off, "metadata_offset": meta_off,
                        "bat_offset": bat_off, "headers": [{"offset": 65536, "sequence": 1}, {"offset": 131072, "sequence": 2}],
                        "metadata_items": [k for k, _, _ in items]}


def build_qcow2(disk: bytes) -> Tuple[bytes, Dict]:
    cb = 16
    cs = 1 << cb
    nclus = (len(disk) + cs - 1) // cs
    hdr_c, rt_c, rb_c, l1_c, l2_c = 0, 1, 2, 3, 4
    nxt = 5
    l2 = [0] * (cs // 8)
    data_clusters = bytearray()
    states = []
    compressed_index, zero_index = 20, 1
    host: Dict[int, int] = {}
    for c in range(nclus):
        chunk = disk[c * cs:(c + 1) * cs]
        if c == zero_index:
            assert chunk.count(0) == len(chunk)
            l2[c] = 1  # QCOW_OFLAG_ZERO, no host cluster
            states.append("zero")
        elif chunk.count(0) == len(chunk):
            states.append("unallocated")
        elif c == compressed_index:
            comp = deflate(chunk)
            off = nxt * cs
            nsect = (off % 512 + len(comp) + 511) // 512
            x = 62 - (cb - 8)
            l2[c] = (1 << 62) | ((nsect - 1) << x) | off
            data_clusters += comp.ljust(cs, b"\0")
            host[nxt] = 1
            nxt += 1
            states.append("compressed")
        else:
            off = nxt * cs
            l2[c] = (1 << 63) | off
            data_clusters += chunk
            host[nxt] = 1
            nxt += 1
            states.append("normal")
    total_host = nxt
    out = bytearray(total_host * cs)
    feats = b""
    for ftype, bit, name in ((0, 0, "dirty bit"), (0, 1, "corrupt bit"), (1, 0, "lazy refcounts"), (2, 0, "bitmaps")):
        feats += struct.pack(">BB46s", ftype, bit, name.encode())
    ext = struct.pack(">II", 0x6803F857, len(feats)) + feats + b"\0" * ((-len(feats)) % 8) + struct.pack(">II", 0, 0)
    h = struct.pack(">4sIQIIQIIQQIIQQQQII", b"QFI\xfb", 3, 0, 0, cb, len(disk), 0, 1, l1_c * cs, rt_c * cs, 1, 0, 0,
                    0, 0, 0, 4, 104)
    out[0:len(h) + len(ext)] = h + ext
    struct.pack_into(">Q", out, rt_c * cs, rb_c * cs)
    for c in [hdr_c, rt_c, rb_c, l1_c, l2_c] + list(host):
        struct.pack_into(">H", out, rb_c * cs + 2 * c, 1)
    struct.pack_into(">Q", out, l1_c * cs, (1 << 63) | (l2_c * cs))
    out[l2_c * cs:l2_c * cs + cs] = struct.pack(f">{cs // 8}Q", *l2)
    out[5 * cs:5 * cs + len(data_clusters)] = data_clusters
    return bytes(out), {"virtual_size": len(disk), "cluster_bits": cb, "version": 3, "cluster_states": states,
                        "host_clusters": total_host, "refcount_order": 4}


# ================================================================ dm-verity

def build_verity(data: bytes, v: Dict) -> Tuple[bytes, Dict]:
    bs = 4096
    salt = bytes.fromhex(v["salt"])
    assert len(data) % bs == 0
    nblocks = len(data) // bs
    per = bs // 32
    levels: List[bytes] = []
    cur = [data[k * bs:(k + 1) * bs] for k in range(nblocks)]
    while True:
        digests = b"".join(hashlib.sha256(salt + blk).digest() for blk in cur)
        hb = [digests[k:k + bs].ljust(bs, b"\0") for k in range(0, len(digests), bs)]
        levels.append(b"".join(hb))
        if len(hb) == 1:
            break
        cur = hb
    root = hashlib.sha256(salt + levels[-1]).hexdigest()
    sb = bytearray(512)
    struct.pack_into("<8sII16s32sIIQH", sb, 0, b"verity\0\0", 1, 1, uuid.UUID(v["uuid"]).bytes, b"sha256", bs, bs,
                     nblocks, len(salt))
    sb[88:88 + len(salt)] = salt
    out = bytes(sb).ljust(bs, b"\0") + b"".join(reversed(levels))
    return out, {"root_hash": root, "salt": v["salt"], "data_blocks": nblocks, "data_block_size": bs,
                 "hash_block_size": bs, "hash_algorithm": "sha256", "levels": len(levels),
                 "level_blocks_top_first": [len(lv) // bs for lv in reversed(levels)], "superblock_version": 1}


# ================================================================ driver

def main() -> None:
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    items: List[Dict] = []
    images: Dict[str, bytes] = {}

    def add(item: Dict, kind: str, data: bytes, details: Dict) -> None:
        write(os.path.join(OUT, item["file"]), data)
        items.append({"id": item["id"], "kind": kind, "file": item["file"], "covers": item["covers"],
                      "bytes": len(data), "sha256": sha256(data), **details})

    for fs in SPEC["filesystems"]:
        if fs["fs"].startswith("ext"):
            e = ExtFS(fs)
            det = e.build(fs["tree"])
            images[fs["id"]] = bytes(e.img)
            add(fs, fs["fs"], images[fs["id"]], {**e.summary(), **det})
        else:
            f = FatFS(fs)
            det = f.build(fs["tree"], SPEC["fat_fragmented"], SPEC["deleted_name"])
            raw = bytes(f.img)
            images[fs["id"]] = raw
            if fs.get("zstd"):
                z, zinfo = zstd_frame(raw)
                add(fs, fs["fs"], z, {"zstd": {**zinfo, "decompressed_sha256": sha256(raw)}, **det})
            else:
                add(fs, fs["fs"], raw, det)
    for q in SPEC.get("squashfs", []):
        sq = SquashFS(q)
        det = sq.build(q["tree"])
        images[q["id"]] = bytes(sq.out)
        add(q, "squashfs", images[q["id"]], det)
    for o in SPEC.get("iso9660", []):
        raw, det = ISO9660(o, images).build()
        images[o["id"]] = raw
        add(o, "iso9660", raw, det)
    for d in SPEC["disks"]:
        if d["scheme"] == "gpt":
            raw, det = build_gpt(d, images)
        else:
            raw, det = build_mbr(d)
        images[d["id"]] = raw
        add(d, "disk-" + d["scheme"], raw, det)
    for v in SPEC["virtual"]:
        if v["kind"] == "zstd":
            src = images[v["of"]]
            z, zinfo = zstd_frame(src)
            add(v, "zstd", z, {"decompresses_to": v["of"], **zinfo, "decompressed_sha256": sha256(src)})
            continue
        disk = images[v["disk"]]
        if v["kind"] == "vhd-fixed":
            raw, det = build_vhd(disk, False)
        elif v["kind"] == "vhd-dynamic":
            raw, det = build_vhd(disk, True)
        elif v["kind"] == "vhdx":
            raw, det = build_vhdx(disk)
        else:
            raw, det = build_qcow2(disk)
        images[v["id"]] = raw
        add(v, v["kind"], raw, {"disk": v["disk"], "virtual_disk_sha256": sha256(disk), **det})
    for v in SPEC["verity"]:
        raw, det = build_verity(images[v["of"]], v)
        add(v, "dm-verity", raw, {"data_image": v["of"], **det})
    by_kind: Dict[str, int] = {}
    for it in items:
        by_kind[it["kind"]] = by_kind.get(it["kind"], 0) + 1
    manifest = {"corpus": "disk-edge (filesystems, partitioned disks, virtual disks; spec-built)",
                "item_count": len(items), "by_kind": dict(sorted(by_kind.items())), "items": items}
    with open(os.path.join(ROOT, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"wrote {len(items)} images")


if __name__ == "__main__":
    main()
