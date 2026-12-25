#!/usr/bin/env python3
"""
build_corpus.py: write the model-edge corpus (model weights, datasets and indexes) from
source/spec.json, and write manifest.json.

Usage:  python3 build_corpus.py      (Python 3.12+, standard library only)

Every file is written from its published specification by this script: GGUF (ggml's
docs/gguf.md), safetensors (huggingface/safetensors README), NumPy .npy/.npz (NEP 1),
PyTorch's zip checkpoint (torch/serialization.py layout, pickle protocol 2 written opcode by
opcode), Apache Parquet (parquet-format Thrift IDL, compact protocol), JSON Lines. No numpy,
torch, safetensors, gguf-py, pyarrow or llama.cpp is used, so the corpus does not agree with
any of them by construction. SQLite files are the one exception: they are written by the
sqlite3 module (SQLite itself is the only reference writer); see README.md.

Deflate, gzip, Zstandard (raw blocks) and Snappy are encoded here too, so every file except
the SQLite ones is byte-identical on every platform.
"""

from __future__ import annotations

import binascii
import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import struct
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "formats")
with open(os.path.join(ROOT, "source", "spec.json"), encoding="utf-8") as _sf:
    SPEC = json.load(_sf)

# ================================================================ values

FLOAT_TYPES = {"F64", "F32", "F16", "BF16", "F8_E4M3", "F8_E5M2", "Q8_0", "Q4_0", "Q4_K"}
SIGNED_TYPES = {"I8", "I16", "I32", "I64"}
UNSIGNED_TYPES = {"U8", "U16", "U32", "U64"}
ITEM_SIZE = {"F64": 8, "F32": 4, "F16": 2, "BF16": 2, "F8_E4M3": 1, "F8_E5M2": 1, "I8": 1, "I16": 2,
             "I32": 4, "I64": 8, "U8": 1, "U16": 2, "U32": 4, "U64": 8, "BOOL": 1}
STRUCT_CODE = {"F64": "d", "F32": "f", "F16": "e", "I8": "b", "I16": "h", "I32": "i", "I64": "q",
               "U8": "B", "U16": "H", "U32": "I", "U64": "Q", "BOOL": "?"}
QUANT_BLOCK = {"Q8_0": (32, 34), "Q4_0": (32, 18), "Q4_K": (256, 144)}


def numel(shape: Sequence[int]) -> int:
    n = 1
    for d in shape:
        n *= d
    return n


def expand(recipe: Dict, n: int) -> List[Any]:
    if "ramp" in recipe:
        s = recipe["ramp"]
        return [((i * 7 + s * 13) % 31 - 15) / 8 for i in range(n)]
    if "quarters" in recipe:
        s = recipe["quarters"]
        return [((i * 3 + s) % 15 - 7) / 4 for i in range(n)]
    if "ints" in recipe:
        s, lo, hi = recipe["ints"], recipe["lo"], recipe["hi"]
        span = hi - lo + 1
        vals = [lo + (i * 37 + s * 11) % span for i in range(n)]
        if n >= 2:  # make sure both ends of the range appear
            vals[0], vals[-1] = lo, hi
        return vals
    if "bools" in recipe:
        s = recipe["bools"]
        return [(i * 5 + s) % 3 == 0 for i in range(n)]
    raise ValueError(recipe)


def fp8_encode(v: float, ebits: int, mbits: int) -> int:
    """Exact values only (the recipes guarantee it). E4M3FN / E5M2, no NaN or infinity used."""
    if v == 0:
        return 0x80 if str(v).startswith("-") else 0
    sign = 0x80 if v < 0 else 0
    a = abs(v)
    bias = (1 << (ebits - 1)) - 1
    e = 0
    while a >= 2:
        a /= 2
        e += 1
    while a < 1:
        a *= 2
        e -= 1
    if e + bias <= 0:  # subnormal
        m = abs(v) / 2 ** (1 - bias) * (1 << mbits)
        assert m == int(m), v
        return sign | int(m)
    m = (a - 1) * (1 << mbits)
    assert m == int(m), v
    return sign | ((e + bias) << mbits) | int(m)


def encode_values(dtype: str, vals: List[Any], endian: str = "<") -> bytes:
    if dtype == "BF16":
        out = bytearray()
        for v in vals:
            bits = struct.unpack("<I", struct.pack("<f", v))[0]
            assert bits & 0xFFFF == 0, v
            out += struct.pack(endian + "H", bits >> 16)
        return bytes(out)
    if dtype == "F8_E4M3":
        return bytes(fp8_encode(v, 4, 3) for v in vals)
    if dtype == "F8_E5M2":
        return bytes(fp8_encode(v, 5, 2) for v in vals)
    code = STRUCT_CODE[dtype]
    return struct.pack(f"{endian}{len(vals)}{code}", *vals)


def f16(v: float) -> bytes:
    return struct.pack("<e", v)


def quantize(dtype: str, n: int, seed: int) -> Tuple[bytes, List[float]]:
    """Block-quantised data and the values it dequantises to (exactly)."""
    qk, _ = QUANT_BLOCK[dtype]
    assert n % qk == 0
    data, vals = bytearray(), []
    for b in range(n // qk):
        if dtype == "Q8_0":
            d = 2.0 ** -(3 + (b + seed) % 4)
            qs = [(i * 29 + seed * 7 + b * 3) % 255 - 127 for i in range(32)]
            data += f16(d) + struct.pack("<32b", *qs)
            vals += [d * q for q in qs]
        elif dtype == "Q4_0":
            d = 2.0 ** -(3 + (b + seed) % 4)
            q = [(i * 5 + seed * 3 + b) % 16 for i in range(32)]
            data += f16(d) + bytes(q[j] | (q[j + 16] << 4) for j in range(16))
            vals += [(x - 8) * d for x in q]
        else:  # Q4_K: 8 sub-blocks of 32 with 6-bit scales and mins
            d = 2.0 ** -(4 + (b + seed) % 3)
            dmin = 2.0 ** -(5 + b % 2)
            sc = [1 + (j * 7 + seed + b) % 63 for j in range(8)]
            mn = [(j * 5 + seed * 3 + b) % 64 for j in range(8)]
            scales = bytearray(12)
            for j in range(4):
                scales[j] = sc[j] | ((sc[j + 4] >> 4) << 6)
                scales[j + 4] = mn[j] | ((mn[j + 4] >> 4) << 6)
                scales[j + 8] = (sc[j + 4] & 0xF) | ((mn[j + 4] & 0xF) << 4)
            q = [[(i * 11 + seed + j) % 16 for i in range(32)] for j in range(8)]
            qs = bytearray()
            for pair in range(4):  # each 32 bytes hold sub-block 2p (low nibbles) and 2p+1 (high)
                lo, hi = q[2 * pair], q[2 * pair + 1]
                qs += bytes(lo[i] | (hi[i] << 4) for i in range(32))
            data += f16(d) + f16(dmin) + scales + qs
            for j in range(8):
                vals += [d * sc[j] * x - dmin * mn[j] for x in q[j]]
    return bytes(data), vals


def tensor_values(t: Dict) -> Tuple[List[Any], Optional[bytes]]:
    """(values in storage order, pre-encoded data for quantised types)."""
    n = numel(t["shape"])
    if t["dtype"] in QUANT_BLOCK:
        data, vals = quantize(t["dtype"], n, t["values"]["quant"])
        return vals, data
    return expand(t["values"], n), None


def values_digest(dtype: str, vals: List[Any]) -> str:
    """SHA-256 of the decoded values as little-endian float64 (float and quantised types),
    int64 (signed), uint64 (unsigned) or uint8 (bool), in storage order."""
    if dtype in FLOAT_TYPES or dtype in ("c8",):
        raw = struct.pack(f"<{len(vals)}d", *vals)
    elif dtype in SIGNED_TYPES:
        raw = struct.pack(f"<{len(vals)}q", *vals)
    elif dtype in UNSIGNED_TYPES:
        raw = struct.pack(f"<{len(vals)}Q", *vals)
    else:
        raw = bytes(1 if v else 0 for v in vals)
    return hashlib.sha256(raw).hexdigest()


def head(vals: List[Any], k: int = 6) -> List[Any]:
    return list(vals[:k])


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# ================================================================ deflate / gzip / zstd / snappy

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
    """LSB-first bit packing (deflate)."""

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

    def done(self) -> bytes:
        if self.n:
            self.bits(0, 8 - self.n)
        return bytes(self.out)


def lz77(data: bytes, window: int = 32768, maxlen: int = 258, minlen: int = 3):
    """Greedy LZ77 with 3-byte hash chains. Yields ("lit", byte) and ("match", length, distance)."""
    n, i = len(data), 0
    heads: Dict[bytes, List[int]] = {}

    def insert(p: int) -> None:
        if p + 3 <= n:
            lst = heads.setdefault(data[p:p + 3], [])
            lst.append(p)
            if len(lst) > 16:
                del lst[0]

    while i < n:
        best, dist = 0, 0
        if i + 3 <= n:
            ml = min(maxlen, n - i)
            for j in reversed(heads.get(data[i:i + 3], ())):
                if i - j > window:
                    break
                ln = 0
                while ln < ml and data[j + ln] == data[i + ln]:
                    ln += 1
                if ln > best:
                    best, dist = ln, i - j
                    if ln == ml:
                        break
        if best >= minlen:
            yield ("match", best, dist)
            for p in (range(i, i + best) if best <= 32 else (i, i + 1, i + best - 2, i + best - 1)):
                insert(p)
            i += best
        else:
            yield ("lit", data[i])
            insert(i)
            i += 1


def deflate(data: bytes) -> bytes:
    """Raw deflate: one fixed-Huffman block."""
    w = BitWriter()
    w.bits(1, 1)
    w.bits(1, 2)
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
    return w.done()


def gzip_bytes(data: bytes) -> bytes:
    """RFC 1952 member: no name, mtime 0, OS 255 (unknown)."""
    return (b"\x1f\x8b\x08\x00" + struct.pack("<I", 0) + b"\x00\xff" + deflate(data)
            + struct.pack("<II", binascii.crc32(data), len(data) & 0xFFFFFFFF))


M64 = (1 << 64) - 1
P1, P2, P3, P4, P5 = (0x9E3779B185EBCA87, 0xC2B2AE3D27D4EB4F, 0x165667B19E3779F9, 0x85EBCA77C2B2AE63,
                      0x27D4EB2F165667C5)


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


def zstd_bytes(data: bytes) -> bytes:
    """RFC 8878 frame: single segment, content size, raw blocks of up to 128 KiB, checksum."""
    size = len(data)
    if size < 256:
        flag, fcs = 0, bytes([size])
    elif size < 65536 + 256:
        flag, fcs = 1, struct.pack("<H", size - 256)
    else:
        flag, fcs = 2, struct.pack("<I", size)
    out = bytearray(struct.pack("<I", 0xFD2FB528) + bytes([0x04 | 0x20 | (flag << 6)]) + fcs)
    parts = [data[j:j + 131072] for j in range(0, size, 131072)] or [b""]
    for k, part in enumerate(parts):
        last = 1 if k == len(parts) - 1 else 0
        out += (last | (len(part) << 3)).to_bytes(3, "little") + part
    out += struct.pack("<I", xxh64(data) & 0xFFFFFFFF)
    return bytes(out)


def varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def snappy_bytes(data: bytes) -> bytes:
    """Raw Snappy (not the framing format): literals and 2-byte-offset copies (4..64 bytes)."""
    out = bytearray(varint(len(data)))
    lit = bytearray()

    def flush() -> None:
        if not lit:
            return
        n = len(lit) - 1
        if n < 60:
            out.append(n << 2)
        elif n < 256:
            out.extend(bytes([60 << 2, n]))
        else:
            out.extend(bytes([61 << 2]) + struct.pack("<H", n))
        out.extend(lit)
        lit.clear()

    for tok in lz77(data, window=65535, maxlen=64, minlen=4):
        if tok[0] == "lit":
            lit.append(tok[1])
        else:
            flush()
            _, ln, d = tok
            out += bytes([((ln - 1) << 2) | 2]) + struct.pack("<H", d)
    flush()
    return bytes(out)


# ================================================================ zip (npz, PyTorch)

DOS_TIME, DOS_DATE = 0, (0 << 9) | (1 << 5) | 1  # 1980-01-01 00:00:00


def zip_archive(members: List[Tuple[str, bytes]], method: str = "store", zip64_local: bool = False,
                align: int = 0) -> bytes:
    """A zip as numpy (zip64_local: force_zip64) or PyTorch's writer (align: 'FB' padding extra
    so each member's data starts on an `align`-byte boundary) lay it out."""
    out, central = bytearray(), bytearray()
    for name, data in members:
        nb = name.encode("utf-8")
        crc = binascii.crc32(data)
        comp = deflate(data) if method == "deflate" else data
        meth = 8 if method == "deflate" else 0
        version = 45 if zip64_local else 20
        extra = b""
        csize = usize = None
        if zip64_local:
            extra = struct.pack("<HHQQ", 1, 16, len(data), len(comp))
            csize = usize = 0xFFFFFFFF
        offset = len(out)
        if align:
            base = offset + 30 + len(nb) + 4
            pad = (-base) % align
            extra = struct.pack("<HH", 0x4246, pad) + b"Z" * pad
        out += struct.pack("<IHHHHHIIIHH", 0x04034B50, version, 0, meth, DOS_TIME, DOS_DATE, crc,
                           len(comp) if csize is None else csize, len(data) if usize is None else usize,
                           len(nb), len(extra)) + nb + extra
        if align:
            assert len(out) % align == 0
        out += comp
        central += struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, (3 << 8) | version, version, 0, meth,
                               DOS_TIME, DOS_DATE, crc, len(comp), len(data), len(nb), 0, 0, 0, 0,
                               0o100644 << 16, offset) + nb
    cd_off = len(out)
    out += central
    out += struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(members), len(members), len(central), cd_off, 0)
    return bytes(out)


# ================================================================ GGUF

GGUF_VTYPE = {"uint8": 0, "int8": 1, "uint16": 2, "int16": 3, "uint32": 4, "int32": 5, "float32": 6,
              "bool": 7, "string": 8, "array": 9, "uint64": 10, "int64": 11, "float64": 12}
GGUF_VFMT = {"uint8": "B", "int8": "b", "uint16": "H", "int16": "h", "uint32": "I", "int32": "i",
             "float32": "f", "bool": "?", "uint64": "Q", "int64": "q", "float64": "d"}
GGML_TYPE = {"F32": 0, "F16": 1, "Q4_0": 2, "Q8_0": 8, "Q4_K": 12, "I8": 24, "I16": 25, "I32": 26,
             "I64": 27, "F64": 28, "BF16": 30}


def gguf_str(s: str, e: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack(e + "Q", len(b)) + b


def gguf_value(vtype: str, value: Any, e: str) -> bytes:
    if vtype == "string":
        return gguf_str(value, e)
    if vtype.startswith("array:"):
        sub = vtype[6:]
        body = b"".join(gguf_value(*(item if sub == "array" else (sub, item)), e) for item in value)
        return struct.pack(e + "IQ", GGUF_VTYPE[sub], len(value)) + body
    return struct.pack(e + GGUF_VFMT[vtype], value)


def gguf_tensor_data(t: Dict, e: str) -> Tuple[bytes, List[Any]]:
    vals, pre = tensor_values(t)
    if pre is not None:
        return pre, vals
    return encode_values(t["dtype"], vals, e), vals


def build_gguf(g: Dict, metadata: List, tensors: List[Dict], path: str) -> Dict:
    e = ">" if g.get("endian") == "big" else "<"
    align = g.get("alignment", 32)
    blobs = [gguf_tensor_data(t, e) for t in tensors]
    order = g.get("data_order", list(range(len(tensors))))
    offsets: Dict[int, int] = {}
    data = bytearray()
    for k in order:
        data += b"\0" * ((-len(data)) % align)
        offsets[k] = len(data)
        data += blobs[k][0]
    for name, off in g.get("offset_override", {}).items():
        offsets[[t["name"] for t in tensors].index(name)] = off
    head_b = bytearray(b"GGUF" + struct.pack(e + "IQQ", 3, len(tensors), len(metadata)))
    for key, vtype, value in metadata:
        vt = "array" if vtype.startswith("array:") else vtype
        head_b += gguf_str(key, e) + struct.pack(e + "I", GGUF_VTYPE[vt]) + gguf_value(vtype, value, e)
    for k, t in enumerate(tensors):
        head_b += gguf_str(t["name"], e) + struct.pack(e + "I", len(t["shape"]))
        head_b += struct.pack(f"{e}{len(t['shape'])}Q", *t["shape"])
        head_b += struct.pack(e + "IQ", GGML_TYPE[t["dtype"]], offsets[k])
    data_start = None
    if tensors:
        head_b += b"\0" * ((-len(head_b)) % align)
        data_start = len(head_b)
        data += b"\0" * ((-len(data)) % align)
    blob = bytes(head_b) + bytes(data)
    if "truncate_data_to" in g:
        blob = blob[:data_start + g["truncate_data_to"]]
    write(path, blob)
    return {
        "version": 3, "endian": "big" if e == ">" else "little", "alignment": align,
        "data_offset": data_start,
        "metadata": [{"key": k, "type": vt, "value": v} for k, vt, v in metadata],
        "tensors": [{"name": t["name"], "ggml_type": t["dtype"], "ggml_type_id": GGML_TYPE[t["dtype"]],
                     "ne": t["shape"], "offset": offsets[k], "nbytes": len(blobs[k][0]),
                     "values_sha256": values_digest(t["dtype"], blobs[k][1]),
                     "values_head": head(blobs[k][1])} for k, t in enumerate(tensors)],
    }


# ================================================================ safetensors

def st_header_order(tensors: List[Dict]) -> List[int]:
    """Reference writer order: larger dtype first, then by name."""
    return sorted(range(len(tensors)), key=lambda k: (-ITEM_SIZE[tensors[k]["dtype"]], tensors[k]["name"]))


def build_safetensors(s: Dict, tensors: List[Dict], metadata: Optional[Dict], path: str,
                      order: str = "reference") -> Dict:
    idx = st_header_order(tensors)
    datas = []
    for t in tensors:
        vals = expand(t["values"], numel(t["shape"]))
        datas.append((encode_values(t["dtype"], vals), vals))
    buf, offs = bytearray(), {}
    for k in idx:
        offs[k] = [len(buf), len(buf) + len(datas[k][0])]
        buf += datas[k][0]
    for name, o in s.get("offsets_override", {}).items():
        offs[[t["name"] for t in tensors].index(name)] = o
    hdr: Dict[str, Any] = {}
    if metadata:
        hdr["__metadata__"] = metadata
    keys = list(reversed(idx)) if order == "reverse" else idx
    for k in keys:
        t = tensors[k]
        hdr[t["name"]] = {"dtype": t["dtype"], "shape": t["shape"], "data_offsets": offs[k]}
    hj = json.dumps(hdr, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    hj += b" " * ((-len(hj)) % 8)
    if s.get("header_pad_to"):
        hj += b" " * s["header_pad_to"]
    n = s.get("header_len_override", len(hj))
    write(path, struct.pack("<Q", n) + hj + bytes(buf))
    return {
        "header_bytes": len(hj), "metadata": metadata,
        "tensors": [{"name": t["name"], "dtype": t["dtype"], "shape": t["shape"], "data_offsets": offs[k],
                     "values_sha256": values_digest(t["dtype"], datas[k][1]),
                     "values_head": head(datas[k][1])} for k, t in enumerate(tensors)],
    }


# ================================================================ NumPy

def npy_descr_repr(dtype: Any) -> str:
    if isinstance(dtype, str):
        return repr(dtype)
    return "[" + ", ".join(f"({n!r}, {d!r})" for n, d in dtype) + "]"


def npy_bytes(n: Dict) -> Tuple[bytes, Dict]:
    major, minor = n.get("version", [1, 0])
    dtype = n["dtype"]
    info: Dict[str, Any] = {"version": [major, minor], "descr": dtype}
    if isinstance(dtype, list):
        recs = n["records"]
        shape = [len(recs)]
        body = bytearray()
        for rec in recs:
            for (fname, fd), v in zip(dtype, rec):
                if fd.endswith("S4"):
                    body += v.encode("ascii").ljust(4, b"\0")
                else:
                    body += struct.pack(fd[0] + {"i4": "i", "f8": "d", "i2": "h"}[fd[1:]], v)
        info["records"] = recs
    elif dtype.startswith("<U"):
        width = int(dtype[2:])
        shape = n["shape"]
        body = b"".join(s.encode("utf-32-le").ljust(4 * width, b"\0") for s in n["strings"])
        info["strings"] = n["strings"]
    else:
        shape = n["shape"]
        count = numel(shape)
        kind = dtype[1:]
        endian = "<" if dtype[0] in "<|" else ">"
        if kind == "c8":
            vals = expand(n["values"], 2 * count)
            body = struct.pack(f"<{2 * count}f", *vals)
            info["values_sha256"] = values_digest("F64", vals)
            info["values_head"] = head(vals)
            info["values_note"] = "complex values as (real, imag) pairs"
        else:
            st = {"f4": "F32", "f8": "F64", "f2": "F16", "i4": "I32", "i8": "I64", "b1": "BOOL"}[kind]
            vals = expand(n["values"], count)
            if n.get("fortran"):
                rows, cols = shape
                stored = [vals[r * cols + c] for c in range(cols) for r in range(rows)]
            else:
                stored = vals
            body = encode_values(st, stored, endian)
            info["values_sha256"] = values_digest(st, vals)
            info["values_head"] = head(vals)
            info["values_order"] = "C (row-major) order, whatever fortran_order says"
    fortran = bool(n.get("fortran"))
    shape_repr = "()" if not shape else "(" + ", ".join(map(str, shape)) + ("," if len(shape) == 1 else "") + ")"
    header = "{'descr': %s, 'fortran_order': %s, 'shape': %s, }" % (npy_descr_repr(dtype), fortran, shape_repr)
    hb = header.encode("utf-8" if major >= 3 else "latin-1")
    lenfmt = "<H" if major == 1 else "<I"
    pre = 6 + 2 + struct.calcsize(lenfmt)
    pad = (-(pre + len(hb) + 1)) % 64
    hb = hb + b" " * pad + b"\n"
    info.update({"shape": shape, "fortran_order": fortran, "header_len": len(hb), "data_bytes": len(body)})
    return b"\x93NUMPY" + bytes([major, minor]) + struct.pack(lenfmt, len(hb)) + hb + bytes(body), info


# ================================================================ PyTorch (pickle protocol 2)

class Pickle:
    """Just enough of the pickle opcode set to write a torch state dict the way torch does."""

    def __init__(self) -> None:
        self.b = bytearray(b"\x80\x02")  # PROTO 2

    def glob(self, module: str, name: str) -> None:
        self.b += b"c" + module.encode() + b"\n" + name.encode() + b"\n"

    def mark(self) -> None:
        self.b += b"("

    def tuple(self) -> None:
        self.b += b"t"

    def empty_tuple(self) -> None:
        self.b += b")"

    def reduce(self) -> None:
        self.b += b"R"

    def str(self, s: str) -> None:
        raw = s.encode("utf-8")
        self.b += b"X" + struct.pack("<I", len(raw)) + raw

    def int(self, v: int) -> None:
        if 0 <= v < 256:
            self.b += b"K" + bytes([v])
        elif 0 <= v < 65536:
            self.b += b"M" + struct.pack("<H", v)
        else:
            self.b += b"J" + struct.pack("<i", v)

    def ints_tuple(self, vals: Sequence[int]) -> None:
        if not vals:
            self.empty_tuple()
            return
        self.mark()
        for v in vals:
            self.int(v)
        self.tuple()

    def ordered_dict(self) -> None:
        self.glob("collections", "OrderedDict")
        self.empty_tuple()
        self.reduce()

    def done(self) -> bytes:
        return bytes(self.b + b".")


TORCH_STORAGE = {"F32": "FloatStorage", "F16": "HalfStorage", "BF16": "BFloat16Storage", "I64": "LongStorage"}


def contiguous_stride(shape: Sequence[int]) -> List[int]:
    st, acc = [], 1
    for d in reversed(shape):
        st.append(acc)
        acc *= d
    return list(reversed(st))


def pickle_tensor(p: Pickle, key: str, dtype: str, numel_: int, offset: int, size: Sequence[int],
                  stride: Sequence[int]) -> None:
    p.glob("torch._utils", "_rebuild_tensor_v2")
    p.mark()
    p.mark()
    p.str("storage")
    p.glob("torch", TORCH_STORAGE[dtype])
    p.str(key)
    p.str("cpu")
    p.int(numel_)
    p.tuple()
    p.b += b"Q"  # BINPERSID
    p.int(offset)
    p.ints_tuple(size)
    p.ints_tuple(stride)
    p.b += b"\x89"  # NEWFALSE: requires_grad
    p.ordered_dict()  # backward hooks
    p.tuple()
    p.reduce()


def build_pytorch(pt: Dict, path: str) -> Dict:
    stem = os.path.splitext(os.path.basename(path))[0]
    p = Pickle()
    p.ordered_dict()
    p.mark()
    storages: List[Tuple[str, bytes]] = []
    entries = []
    if "storage" in pt:
        st = pt["storage"]
        vals = expand(st["values"], st["numel"])
        storages.append(("0", encode_values(st["dtype"], vals)))
        for v in pt["views"]:
            p.str(v["name"])
            pickle_tensor(p, "0", st["dtype"], st["numel"], v["offset"], v["size"], v["stride"])
            view = view_values(vals, v["offset"], v["size"], v["stride"])
            entries.append({"name": v["name"], "dtype": st["dtype"], "size": v["size"], "stride": v["stride"],
                            "storage_key": "0", "storage_offset": v["offset"],
                            "values_sha256": values_digest(st["dtype"], view), "values_head": head(view)})
    else:
        for k, t in enumerate(pt["tensors"]):
            vals = expand(t["values"], numel(t["shape"]))
            storages.append((str(k), encode_values(t["dtype"], vals)))
            p.str(t["name"])
            pickle_tensor(p, str(k), t["dtype"], numel(t["shape"]), 0, t["shape"], contiguous_stride(t["shape"]))
            entries.append({"name": t["name"], "dtype": t["dtype"], "size": t["shape"],
                            "stride": contiguous_stride(t["shape"]), "storage_key": str(k), "storage_offset": 0,
                            "values_sha256": values_digest(t["dtype"], vals), "values_head": head(vals)})
    if "unsafe_call" in pt:
        mod, fn, arg = pt["unsafe_call"]
        p.str("note")
        p.glob(mod, fn)
        p.mark()
        p.str(arg)
        p.tuple()
        p.reduce()
    p.b += b"u"  # SETITEMS
    members = [(f"{stem}/data.pkl", p.done()), (f"{stem}/byteorder", b"little")]
    members += [(f"{stem}/data/{k}", d) for k, d in storages]
    members += [(f"{stem}/version", b"3\n"),
                (f"{stem}/.data/serialization_id", sha256(stem.encode()).encode()[:40])]
    write(path, zip_archive(members, align=64))
    return {"archive_prefix": stem + "/", "records": [m[0] for m in members], "tensors": entries,
            "storages": {k: {"nbytes": len(d)} for k, d in storages}}


def view_values(vals: List[Any], offset: int, size: Sequence[int], stride: Sequence[int]) -> List[Any]:
    out: List[Any] = []

    def rec(dim: int, base: int) -> None:
        if dim == len(size):
            out.append(vals[base])
            return
        for i in range(size[dim]):
            rec(dim + 1, base + i * stride[dim])

    rec(0, offset)
    return out


# ================================================================ Parquet (Thrift compact protocol)

CT = {"bool_true": 1, "bool_false": 2, "byte": 3, "i16": 4, "i32": 5, "i64": 6, "double": 7, "binary": 8,
      "list": 9, "struct": 12}


def zigzag(n: int) -> int:
    return (n << 1) ^ (n >> 63)


class Thrift:
    """Thrift compact protocol writer. A struct is a list of (field_id, type, value); types:
    i32, i64, binary, string, bool, double, struct, list:<elem>."""

    @staticmethod
    def struct(fields: List[Tuple[int, str, Any]]) -> bytes:
        out, last = bytearray(), 0
        for fid, ftype, val in sorted(fields, key=lambda f: f[0]):
            if val is None:
                continue
            if ftype == "bool":
                tcode = CT["bool_true"] if val else CT["bool_false"]
            else:
                tcode = CT[Thrift.base(ftype)]
            delta = fid - last
            if 0 < delta <= 15:
                out.append((delta << 4) | tcode)
            else:
                out.append(tcode)
                out += varint(zigzag(fid))
            last = fid
            if ftype != "bool":
                out += Thrift.value(ftype, val)
        out.append(0)
        return bytes(out)

    @staticmethod
    def base(ftype: str) -> str:
        if ftype.startswith("list:"):
            return "list"
        return {"string": "binary"}.get(ftype, ftype)

    @staticmethod
    def value(ftype: str, val: Any) -> bytes:
        if ftype in ("i32", "i64", "i16"):
            return varint(zigzag(val))
        if ftype == "double":
            return struct.pack("<d", val)
        if ftype in ("binary", "string"):
            raw = val.encode("utf-8") if isinstance(val, str) else val
            return varint(len(raw)) + raw
        if ftype == "struct":
            return Thrift.struct(val)
        if ftype.startswith("list:"):
            elem = ftype[5:]
            code = CT[Thrift.base(elem)]
            head_b = bytes([(len(val) << 4) | code]) if len(val) < 15 else bytes([0xF0 | code]) + varint(len(val))
            return head_b + b"".join(Thrift.value(elem, v) for v in val)
        raise ValueError(ftype)


PQ_TYPE = {"BOOLEAN": 0, "INT32": 1, "INT64": 2, "DOUBLE": 5, "BYTE_ARRAY": 6}
PQ_CODEC = {"UNCOMPRESSED": 0, "SNAPPY": 1, "GZIP": 2, "ZSTD": 6}
ENC_PLAIN, ENC_RLE, ENC_RLE_DICT = 0, 3, 8


def compress(codec: str, data: bytes) -> bytes:
    return {"UNCOMPRESSED": lambda d: d, "SNAPPY": snappy_bytes, "GZIP": gzip_bytes,
            "ZSTD": zstd_bytes}[codec](data)


def bit_width(max_value: int) -> int:
    return max_value.bit_length()


def rle_runs(levels: List[int], width: int) -> bytes:
    """RLE/bit-packing hybrid using only RLE runs."""
    out, i = bytearray(), 0
    nbytes = (width + 7) // 8
    while i < len(levels):
        j = i
        while j < len(levels) and levels[j] == levels[i]:
            j += 1
        out += varint((j - i) << 1) + levels[i].to_bytes(nbytes, "little")
        i = j
    return bytes(out)


def bitpacked(values: List[int], width: int) -> bytes:
    """RLE/bit-packing hybrid using one bit-packed run (padded to a multiple of 8 values)."""
    padded = values + [0] * ((-len(values)) % 8)
    acc, nbits, out = 0, 0, bytearray()
    for v in padded:
        acc |= v << nbits
        nbits += width
        while nbits >= 8:
            out.append(acc & 0xFF)
            acc >>= 8
            nbits -= 8
    return varint(((len(padded) // 8) << 1) | 1) + bytes(out)


def plain(ptype: str, vals: List[Any]) -> bytes:
    if ptype == "INT64":
        return struct.pack(f"<{len(vals)}q", *vals)
    if ptype == "INT32":
        return struct.pack(f"<{len(vals)}i", *vals)
    if ptype == "DOUBLE":
        return struct.pack(f"<{len(vals)}d", *vals)
    if ptype == "BOOLEAN":
        out = bytearray((len(vals) + 7) // 8)
        for i, v in enumerate(vals):
            if v:
                out[i // 8] |= 1 << (i % 8)
        return bytes(out)
    return b"".join(struct.pack("<I", len(v.encode("utf-8"))) + v.encode("utf-8") for v in vals)


def stat_bytes(ptype: str, v: Any) -> bytes:
    if ptype == "BYTE_ARRAY":
        return v.encode("utf-8")
    return plain(ptype, [v])


UNCOMPRESSED_TOTAL = [0]  # header + uncompressed page bytes of the current column chunk


def page(codec: str, crc: bool, kind: str, uncompressed: bytes, compressed: bytes, sub: List) -> bytes:
    ptype = {"data": 0, "dict": 2, "v2": 3}[kind]
    field = {"data": 5, "dict": 7, "v2": 8}[kind]
    fields = [(1, "i32", ptype), (2, "i32", len(uncompressed)), (3, "i32", len(compressed)),
              (field, "struct", sub)]
    if crc:
        c = binascii.crc32(compressed)
        fields.append((4, "i32", c - (1 << 32) if c >= 1 << 31 else c))
    hdr = Thrift.struct(fields)
    UNCOMPRESSED_TOTAL[0] += len(hdr) + len(uncompressed)
    return hdr + compressed


FLAT_COLUMNS = [("id", "INT64", False), ("domain", "BYTE_ARRAY", False), ("title", "BYTE_ARRAY", False),
                ("approx_tokens", "INT32", False), ("score", "DOUBLE", True), ("in_force", "BOOLEAN", False)]


def build_parquet(q: Dict, rows: List[List[Any]], path: str) -> Dict:
    codec, crc = q["codec"], bool(q.get("crc"))
    out = bytearray(b"PAR1")
    row_groups, columns_info = [], []
    if q.get("nested"):
        return build_parquet_nested(q, path)
    starts = []
    pos = 0
    for n in q["row_groups"]:
        starts.append((pos, pos + n))
        pos += n
    assert pos == len(rows)
    for lo, hi in starts:
        chunks, rg_bytes = [], 0
        for ci, (name, ptype, optional) in enumerate(FLAT_COLUMNS):
            col = [r[ci] for r in rows[lo:hi]]
            present = [v for v in col if v is not None]
            defs = [0 if v is None else 1 for v in col]
            chunk_start = len(out)
            UNCOMPRESSED_TOTAL[0] = 0
            dict_off = None
            encodings = {ENC_RLE} if optional else set()
            if name in q.get("dictionary", []):
                uniq: List[Any] = []
                for v in present:
                    if v not in uniq:
                        uniq.append(v)
                raw = plain(ptype, uniq)
                dict_off = len(out)
                out += page(codec, crc, "dict", raw, compress(codec, raw),
                            [(1, "i32", len(uniq)), (2, "i32", ENC_PLAIN)])
                width = max(1, bit_width(len(uniq) - 1))
                values_raw = bytes([width]) + bitpacked([uniq.index(v) for v in present], width)
                encodings |= {ENC_PLAIN, ENC_RLE_DICT}
                value_enc = ENC_RLE_DICT
            else:
                values_raw = plain(ptype, present)
                encodings.add(ENC_PLAIN)
                value_enc = ENC_PLAIN
            data_off = len(out)
            stats = None
            if q.get("statistics"):
                stats = [(3, "i64", len(col) - len(present))]
                if present:
                    key = (lambda v: v.encode("utf-8")) if ptype == "BYTE_ARRAY" else (lambda v: v)
                    stats += [(5, "binary", stat_bytes(ptype, max(present, key=key))),
                              (6, "binary", stat_bytes(ptype, min(present, key=key)))]
            if q["page"] == "v2":
                levels = rle_runs(defs, 1) if optional else b""
                comp = compress(codec, values_raw)
                sub = [(1, "i32", len(col)), (2, "i32", len(col) - len(present)), (3, "i32", len(col)),
                       (4, "i32", value_enc), (5, "i32", len(levels)), (6, "i32", 0), (7, "bool", True)]
                if stats:
                    sub.append((8, "struct", stats))
                out += page(codec, crc, "v2", levels + values_raw, levels + comp, sub)
            else:
                body = b""
                if optional:
                    lv = rle_runs(defs, 1)
                    body += struct.pack("<I", len(lv)) + lv
                body += values_raw
                sub = [(1, "i32", len(col)), (2, "i32", value_enc), (3, "i32", ENC_RLE), (4, "i32", ENC_RLE)]
                if stats:
                    sub.append((5, "struct", stats))
                out += page(codec, crc, "data", body, compress(codec, body), sub)
            size = len(out) - chunk_start
            rg_bytes += UNCOMPRESSED_TOTAL[0]
            meta = [(1, "i32", PQ_TYPE[ptype]), (2, "list:i32", sorted(encodings)), (3, "list:string", [name]),
                    (4, "i32", PQ_CODEC[codec]), (5, "i64", len(col)), (6, "i64", UNCOMPRESSED_TOTAL[0]),
                    (7, "i64", size),
                    (9, "i64", data_off), (11, "i64", dict_off)]
            if stats:
                meta.append((12, "struct", stats))
            chunks.append([(2, "i64", chunk_start), (3, "struct", meta)])
        row_groups.append([(1, "list:struct", chunks), (2, "i64", rg_bytes), (3, "i64", hi - lo)])
    schema = [[(4, "string", "schema"), (5, "i32", len(FLAT_COLUMNS))]]
    for name, ptype, optional in FLAT_COLUMNS:
        el = [(1, "i32", PQ_TYPE[ptype]), (3, "i32", 1 if optional else 0), (4, "string", name)]
        if ptype == "BYTE_ARRAY":
            el += [(6, "i32", 0), (10, "struct", [(1, "struct", [])])]  # UTF8 / STRING
        schema.append(el)
        columns_info.append({"name": name, "physical_type": ptype, "optional": optional,
                             "string": ptype == "BYTE_ARRAY"})
    kv = [[(1, "string", k), (2, "string", v)] for k, v in q.get("kv", [])]
    fmd = Thrift.struct([(1, "i32", 1), (2, "list:struct", schema), (3, "i64", len(rows)),
                         (4, "list:struct", row_groups), (5, "list:struct", kv or None),
                         (6, "string", "file-corpus model-edge build_corpus.py")])
    out += fmd + struct.pack("<I", len(fmd)) + b"PAR1"
    write(path, bytes(out))
    return {"codec": codec, "page_version": q["page"], "dictionary_columns": q.get("dictionary", []),
            "row_groups": q["row_groups"], "num_rows": len(rows), "columns": columns_info,
            "key_value_metadata": dict(q.get("kv", [])), "page_crc": crc,
            "rows": rows}


def build_parquet_nested(q: Dict, path: str) -> Dict:
    lists = q["lists"]
    out = bytearray(b"PAR1")
    # column 1: id INT64 REQUIRED
    ids = list(range(1, len(lists) + 1))
    c1 = len(out)
    raw = plain("INT64", ids)
    out += page("UNCOMPRESSED", False, "data", raw, raw,
                [(1, "i32", len(ids)), (2, "i32", ENC_PLAIN), (3, "i32", ENC_RLE), (4, "i32", ENC_RLE)])
    c1_size = len(out) - c1
    # column 2: numbers.list.element, max rep 1, max def 3
    reps, defs, vals = [], [], []
    for lst in lists:
        if lst is None:
            reps.append(0)
            defs.append(0)
        elif not lst:
            reps.append(0)
            defs.append(1)
        else:
            for k, v in enumerate(lst):
                reps.append(0 if k == 0 else 1)
                defs.append(2 if v is None else 3)
                if v is not None:
                    vals.append(v)
    rl, dl = rle_runs(reps, 1), rle_runs(defs, 2)
    body = struct.pack("<I", len(rl)) + rl + struct.pack("<I", len(dl)) + dl + plain("INT32", vals)
    c2 = len(out)
    out += page("UNCOMPRESSED", False, "data", body, body,
                [(1, "i32", len(defs)), (2, "i32", ENC_PLAIN), (3, "i32", ENC_RLE), (4, "i32", ENC_RLE)])
    c2_size = len(out) - c2
    chunks = [
        [(2, "i64", c1), (3, "struct", [(1, "i32", 2), (2, "list:i32", [ENC_PLAIN, ENC_RLE]),
                                        (3, "list:string", ["id"]), (4, "i32", 0), (5, "i64", len(ids)),
                                        (6, "i64", c1_size), (7, "i64", c1_size), (9, "i64", c1)])],
        [(2, "i64", c2), (3, "struct", [(1, "i32", 1), (2, "list:i32", [ENC_PLAIN, ENC_RLE]),
                                        (3, "list:string", ["numbers", "list", "element"]), (4, "i32", 0),
                                        (5, "i64", len(defs)), (6, "i64", c2_size), (7, "i64", c2_size),
                                        (9, "i64", c2)])],
    ]
    schema = [
        [(4, "string", "schema"), (5, "i32", 2)],
        [(1, "i32", 2), (3, "i32", 0), (4, "string", "id")],
        [(3, "i32", 1), (4, "string", "numbers"), (5, "i32", 1), (6, "i32", 3), (10, "struct", [(3, "struct", [])])],
        [(3, "i32", 2), (4, "string", "list"), (5, "i32", 1)],
        [(1, "i32", 1), (3, "i32", 1), (4, "string", "element")],
    ]
    rg = [(1, "list:struct", chunks), (2, "i64", c1_size + c2_size), (3, "i64", len(lists))]
    fmd = Thrift.struct([(1, "i32", 1), (2, "list:struct", schema), (3, "i64", len(lists)),
                         (4, "list:struct", [rg]), (6, "string", "file-corpus model-edge build_corpus.py")])
    out += fmd + struct.pack("<I", len(fmd)) + b"PAR1"
    write(path, bytes(out))
    return {"codec": "UNCOMPRESSED", "page_version": "v1", "num_rows": len(lists),
            "columns": [{"name": "id", "physical_type": "INT64", "optional": False},
                        {"name": "numbers", "logical_type": "LIST", "element": "INT32 OPTIONAL", "optional": True}],
            "rows": [[i, lst] for i, lst in zip(ids, lists)],
            "repetition_levels": reps, "definition_levels": defs}


# ================================================================ SQLite

SQLITE_VERSION_FIELD = 3045000  # header bytes 96-99 ("SQLITE_VERSION_NUMBER" of the last writer)


def chunk_rows() -> List[Tuple]:
    rows = []
    for i, r in enumerate(SPEC["parquet"]["rows"]):
        rid, domain, title, toks, score, in_force = r
        text = (f"{title}. Chunk {i} of the model-edge corpus: synthetic reference text about {domain}"
                f" with the words retrieval, index and porter stemming.")
        rows.append((f"{domain}-{rid:04d}", domain, f"{domain}_src", "v1", 1 if in_force else 0, title,
                     f"section {i % 3}", f"{domain}/{rid}.md", f"https://example.invalid/{domain}/{rid}",
                     "CC-BY-4.0", toks, text))
    return rows


def build_sqlite(d: Dict, path: str) -> Dict:
    info: Dict[str, Any] = {"queries": []}
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = os.path.join(tmpdir, "db.sqlite")
        with contextlib.closing(sqlite3.connect(tmp, isolation_level=None)) as con:
            x = con.execute
            x("PRAGMA secure_delete = ON")  # zero freed space, so the bytes don't depend on SQLite's scratch data
            i = d["id"]
            if i == "d01-schema-objects":
                x("PRAGMA user_version = 20261210")
                x("PRAGMA application_id = 1296385860")  # 'MODE'
                x("BEGIN")
                x("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL, price REAL, raw BLOB, note TEXT,"
                  " name_len INTEGER GENERATED ALWAYS AS (length(name)) VIRTUAL)")
                x("CREATE TABLE kv (k TEXT PRIMARY KEY, v ANY) WITHOUT ROWID")
                x("CREATE TABLE strict_t (a INTEGER, b TEXT, c BLOB, d REAL, e ANY) STRICT")
                x("CREATE INDEX items_name ON items(name)")
                x("CREATE VIEW cheap AS SELECT id, name FROM items WHERE price < 2")
                x("CREATE TABLE audit (item_id INTEGER, action TEXT)")
                x("CREATE TRIGGER items_ins AFTER INSERT ON items BEGIN INSERT INTO audit VALUES (new.id, 'insert'); END")
                x("INSERT INTO items (id, name, price, raw, note) VALUES (1, 'apple', 1.5, x'00ff10', NULL),"
                  " (2, 'café 日本 \U0001F600', -0.0, x'', 'emoji and CJK'), (3, '', 1e300, NULL, ''),"
                  " (9223372036854775807, 'max rowid', 2.5, zeroblob(4), 'largest rowid')")
                x("INSERT INTO kv VALUES ('int', 42), ('real', 3.25), ('text', 'x'), ('blob', x'cafe'), ('null', NULL)")
                x("INSERT INTO strict_t VALUES (-9223372036854775808, 'min int', x'01', 0.1, 'any')")
                x("COMMIT")
                info["queries"] = [
                    ["SELECT id, name, price, hex(raw), note, name_len FROM items ORDER BY id", None],
                    ["SELECT k, typeof(v), quote(v) FROM kv ORDER BY k", None],
                    ["SELECT a, b, hex(c), d, e FROM strict_t", None],
                    ["SELECT * FROM cheap ORDER BY id", None],
                    ["SELECT item_id, action FROM audit ORDER BY item_id", None],
                    ["SELECT type, name, tbl_name FROM sqlite_schema ORDER BY name", None],
                ]
                info["tables_for_btree_check"] = ["items"]
            elif i == "d02-fts5-rag-index":
                x("BEGIN")
                x("""CREATE TABLE chunks (rowid INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL, domain TEXT NOT NULL,
                     source_id TEXT NOT NULL, version TEXT NOT NULL, in_force INTEGER NOT NULL, title TEXT NOT NULL,
                     section TEXT NOT NULL, path TEXT NOT NULL, url TEXT NOT NULL, license TEXT NOT NULL,
                     approx_tokens INTEGER NOT NULL, text TEXT NOT NULL)""")
                x("""CREATE VIRTUAL TABLE chunks_fts USING fts5(title, section, text, content='chunks',
                     content_rowid='rowid', tokenize='porter unicode61')""")
                x("CREATE TABLE lineages (id TEXT PRIMARY KEY, domain TEXT NOT NULL, topic TEXT NOT NULL,"
                  " summary TEXT NOT NULL, chain_json TEXT NOT NULL)")
                con.executemany("INSERT INTO chunks (id, domain, source_id, version, in_force, title, section, path,"
                                " url, license, approx_tokens, text) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", chunk_rows())
                x("INSERT INTO chunks_fts (rowid, title, section, text) SELECT rowid, title, section, text FROM chunks")
                x("INSERT INTO lineages VALUES ('tcp', 'rfcs', 'TCP', 'RFC 793 superseded by RFC 9293',"
                  " '[{\"id\":\"rfc793\"},{\"id\":\"rfc9293\"}]')")
                x("COMMIT")
                info["queries"] = [
                    ["SELECT c.id FROM chunks_fts JOIN chunks c ON c.rowid = chunks_fts.rowid"
                     " WHERE chunks_fts MATCH '\"transmission\" AND \"control\"' ORDER BY c.id", None],
                    ["SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'stem*'", None],
                    ["SELECT id, in_force FROM chunks WHERE domain = 'rfcs' ORDER BY id", None],
                    ["SELECT name FROM sqlite_schema WHERE name LIKE 'chunks_fts%' ORDER BY name", None],
                ]
            elif i == "d03-utf16le":
                x("PRAGMA encoding = 'UTF-16le'")
                x("BEGIN")
                x("CREATE TABLE words (id INTEGER PRIMARY KEY, word TEXT)")
                x("INSERT INTO words VALUES (1, 'plain'), (2, 'café'), (3, '日本語'),"
                  " (4, '\U0001F600 astral'), (5, 'שלום')")
                x("COMMIT")
                info["queries"] = [["SELECT id, word, length(word) FROM words ORDER BY id", None],
                                   ["PRAGMA encoding", None]]
                info["tables_for_btree_check"] = ["words"]
            elif i == "d04-overflow-small-pages":
                x("PRAGMA page_size = 512")
                x("BEGIN")
                x("CREATE TABLE big (id INTEGER PRIMARY KEY, label TEXT, payload BLOB)")
                blob = bytes((k * 31 + 7) % 256 for k in range(20000))
                x("INSERT INTO big VALUES (1, ?, ?)", ("x" * 5000, blob))
                for k in range(2, 202):
                    x("INSERT INTO big VALUES (?, ?, ?)", (k, f"row {k}", bytes([k % 256]) * (k % 40)))
                x("COMMIT")
                info["queries"] = [["SELECT id, length(label), length(payload), hex(substr(payload, 19990, 11))"
                                    " FROM big WHERE id = 1", None],
                                   ["SELECT count(*), sum(length(payload)) FROM big", None],
                                   ["PRAGMA page_size", None]]
                info["tables_for_btree_check"] = ["big"]
                info["payload_sha256"] = sha256(blob)
            elif i == "d05-freelist-autovacuum":
                x("PRAGMA auto_vacuum = INCREMENTAL")
                x("PRAGMA page_size = 1024")
                x("BEGIN")
                x("CREATE TABLE t (id INTEGER PRIMARY KEY, body TEXT)")
                for k in range(1, 301):
                    x("INSERT INTO t VALUES (?, ?)", (k, f"row {k} " + "abcdefgh" * 20))
                x("COMMIT")
                x("DELETE FROM t WHERE id > 100")
                info["queries"] = [["SELECT count(*), max(id) FROM t", None], ["PRAGMA auto_vacuum", None],
                                   ["PRAGMA freelist_count", None], ["PRAGMA page_count", None]]
            elif i == "d06-json-jsonb":
                x("BEGIN")
                x("CREATE TABLE docs (id INTEGER PRIMARY KEY, as_text TEXT, as_jsonb BLOB)")
                for k, doc in enumerate(['{"a":1,"b":[true,null,"x"]}', '{"nested":{"deep":{"k":"café"}}}',
                                         '[1,2.5,-3e10,"\\u00e9"]', '{}']):
                    x("INSERT INTO docs VALUES (?, ?, jsonb(?))", (k + 1, doc, doc))
                x("COMMIT")
                info["queries"] = [["SELECT id, as_text, hex(as_jsonb), json(as_jsonb) FROM docs ORDER BY id", None],
                                   ["SELECT json_extract(as_jsonb, '$.nested.deep.k') FROM docs WHERE id = 2", None]]
            for q in info["queries"]:
                q[1] = [list(r) for r in con.execute(q[0]).fetchall()]
        with open(tmp, "rb") as f:
            raw = bytearray(f.read())
    raw[96:100] = struct.pack(">I", SQLITE_VERSION_FIELD)
    write(path, bytes(raw))
    hdr = bytes(raw[:100])
    page_size = struct.unpack(">H", hdr[16:18])[0]
    info["header"] = {
        "page_size": 65536 if page_size == 1 else page_size,
        "page_count": struct.unpack(">I", hdr[28:32])[0],
        "freelist_trunk": struct.unpack(">I", hdr[32:36])[0],
        "freelist_count": struct.unpack(">I", hdr[36:40])[0],
        "schema_format": struct.unpack(">I", hdr[44:48])[0],
        "autovacuum_largest_root": struct.unpack(">I", hdr[52:56])[0],
        "text_encoding": {1: "UTF-8", 2: "UTF-16le", 3: "UTF-16be"}[struct.unpack(">I", hdr[56:60])[0]],
        "user_version": struct.unpack(">I", hdr[60:64])[0],
        "incremental_vacuum": struct.unpack(">I", hdr[64:68])[0],
        "application_id": struct.unpack(">I", hdr[68:72])[0],
    }
    return info


# ================================================================ JSONL

def canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


SYSTEM = "You are guap-admin, an offline Windows and Linux administration assistant."


def sft_records() -> List[Dict]:
    recs = []
    for r in SPEC["parquet"]["rows"][:6]:
        rid, domain, title, toks, score, in_force = r
        recs.append({"messages": [{"role": "system", "content": SYSTEM},
                                  {"role": "user", "content": f"Summarise {title or 'this document'}."},
                                  {"role": "assistant", "content": f"{title} is a {domain} reference."
                                   f" It is {'in force' if in_force else 'superseded'}."}],
                     "meta": {"domain": domain, "doc_id": f"{domain}-{rid:04d}", "approx_tokens": toks}})
    return recs


def build_jsonl(j: Dict) -> Dict:
    i = j["id"]
    info: Dict[str, Any] = {}
    if i == "j01-chatml-sft":
        recs = sft_records()
        raw = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs).encode("utf-8")
    elif i == "j02-bom-crlf-blank":
        recs = [{"id": 1, "text": "first"}, {"id": 2, "text": "second\r\nwith an escaped CRLF"},
                {"id": 3, "text": "last, no newline after me"}]
        lines = [json.dumps(r) for r in recs]
        raw = ("﻿" + lines[0] + "\r\n\r\n   \r\n" + lines[1] + "\r\n\t\r\n" + lines[2]).encode("utf-8")
    elif i == "j03-unicode-escapes":
        texts = ["café 日本語 \U0001F600", "line separator and paragraph",
                 "é (NFD) vs é (NFC)", "nul:\u0000:end", "שלום مرحبا"]
        recs = []
        lines = []
        for k, t in enumerate(texts):
            recs.append({"id": k * 2 + 1, "form": "raw", "text": t})
            lines.append(json.dumps(recs[-1], ensure_ascii=False))
            recs.append({"id": k * 2 + 2, "form": "escaped", "text": t})
            lines.append(json.dumps(recs[-1], ensure_ascii=True))
        raw = ("\n".join(lines) + "\n").encode("utf-8")
    elif i == "j04-numbers-and-keys":
        nested: Any = "bottom"
        for _ in range(64):
            nested = [nested]
        lines = [
            '{"id":1,"big":9007199254740993,"bigger":18446744073709551616}',
            '{"id":2,"neg_zero":-0,"overflow":1E400,"tiny":5e-324}',
            '{"id":3,"float_one":1.0,"int_one":1}',
            '{"id":4,"dup":"first","dup":"second"}',
            json.dumps({"id": 5, "deep": nested}, separators=(",", ":")),
        ]
        raw = ("\n".join(lines) + "\n").encode("utf-8")
        recs = [json.loads(line) for line in lines]
        info["notes"] = {"1": "big = 2^53 + 1 (not exact as a double); bigger = 2^64",
                         "2": "-0 is an integer; 1E400 overflows a double (Python: inf); 5e-324 is the"
                              " smallest subnormal", "4": "duplicate key: Python keeps the last value"}
    elif i == "j05-long-record":
        long_text = ("retrieval " * 30000)[:299000]
        recs = [{"id": 1, "text": "short"}, {"id": 2, "text": long_text}, {"id": 3, "text": "short again"}]
        raw = "".join(json.dumps(r) + "\n" for r in recs).encode("utf-8")
    elif i == "j90-invalid-lines":
        lines = [b'{"id":1,"ok":true}', b'{"id":2,"trailing":true,}', b"{'id':3}", b'{"id":4,"x":NaN}',
                 b'{"id":5,"s":"\\ud800"}', b'{"id":6,"s":"\xff"}', b'{"id":7,"s":"cut',
                 b'{"id":8,"ok":true}']
        raw = b"\n".join(lines) + b"\n"
        info["lines"] = [{"line": 1, "valid": True}, {"line": 2, "valid": False, "why": "trailing comma"},
                         {"line": 3, "valid": False, "why": "single quotes"},
                         {"line": 4, "valid": False, "why": "NaN is not JSON (Python accepts it by default)"},
                         {"line": 5, "valid": False, "why": "lone high surrogate escape: valid JSON grammar,"
                          " but not a Unicode string (Python accepts it)"},
                         {"line": 6, "valid": False, "why": "byte 0xFF is not UTF-8"},
                         {"line": 7, "valid": False, "why": "record cut off"}, {"line": 8, "valid": True}]
        write(os.path.join(OUT, j["file"]), raw)
        return {**info, "bytes": len(raw), "sha256": sha256(raw)}
    else:
        raise ValueError(i)
    write(os.path.join(OUT, j["file"]), raw)
    info.update({"records": len(recs), "record_sha256": [sha256(canon(r).encode("utf-8")) for r in recs]})
    if i in ("j01-chatml-sft", "j02-bom-crlf-blank", "j03-unicode-escapes"):
        info["records_json"] = recs
    return info


# ================================================================ Hugging Face folder

def hf_files() -> Dict[str, Any]:
    tokens = SPEC["tokens"]
    return {
        "config.json": {"architectures": ["LlamaForCausalLM"], "model_type": "llama", "hidden_size": 16,
                        "intermediate_size": 32, "num_attention_heads": 2, "num_hidden_layers": 0,
                        "num_key_value_heads": 1, "vocab_size": len(tokens), "max_position_embeddings": 32768,
                        "rms_norm_eps": 1e-05, "rope_theta": 10000.0, "torch_dtype": "bfloat16",
                        "tie_word_embeddings": False, "bos_token_id": 1, "eos_token_id": 4,
                        "transformers_version": "4.57.0"},
        "generation_config.json": {"_from_model_config": True, "bos_token_id": 1, "eos_token_id": [2, 4],
                                   "do_sample": True, "temperature": 0.7, "top_p": 0.95,
                                   "transformers_version": "4.57.0"},
        "special_tokens_map.json": {"bos_token": "<s>", "eos_token": "<|im_end|>", "unk_token": "<unk>",
                                    "additional_special_tokens": ["<|im_start|>", "<|im_end|>"]},
        "tokenizer_config.json": {
            "add_bos_token": True, "add_eos_token": False, "bos_token": "<s>", "eos_token": "<|im_end|>",
            "unk_token": "<unk>", "pad_token": None, "model_max_length": 32768,
            "chat_template": SPEC["chat_template"], "clean_up_tokenization_spaces": False,
            "tokenizer_class": "PreTrainedTokenizerFast",
            "added_tokens_decoder": {str(k): {"content": tokens[k], "lstrip": False, "normalized": False,
                                              "rstrip": False, "single_word": False, "special": True}
                                     for k in range(5)}},
        "tokenizer.json": {
            "version": "1.0", "truncation": None, "padding": None,
            "added_tokens": [{"id": k, "content": tokens[k], "single_word": False, "lstrip": False,
                              "rstrip": False, "normalized": False, "special": True} for k in range(5)],
            "normalizer": None,
            "pre_tokenizer": {"type": "ByteLevel", "add_prefix_space": False, "trim_offsets": True,
                              "use_regex": True},
            "post_processor": None,
            "decoder": {"type": "ByteLevel", "add_prefix_space": True, "trim_offsets": True, "use_regex": True},
            "model": {"type": "BPE", "dropout": None, "unk_token": "<unk>", "continuing_subword_prefix": None,
                      "end_of_word_suffix": None, "fuse_unk": False, "byte_fallback": False,
                      "ignore_merges": False, "vocab": {t: k for k, t in enumerate(tokens)},
                      "merges": [m.split(" ") for m in SPEC["merges"]]}},
    }


def build_hf(h: Dict) -> Dict:
    base = os.path.join(OUT, h["dir"])
    files = {}
    for name, obj in hf_files().items():
        raw = (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        write(os.path.join(base, name), raw)
        files[name] = {"bytes": len(raw), "sha256": sha256(raw), "json_sha256": sha256(canon(obj).encode("utf-8"))}
    st = build_safetensors({}, h["tensors"], {"format": "pt"}, os.path.join(base, "model.safetensors"))
    raw = open(os.path.join(base, "model.safetensors"), "rb").read()
    files["model.safetensors"] = {"bytes": len(raw), "sha256": sha256(raw), "safetensors": st}
    return files


# ================================================================ driver

def write(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def file_record(rel: str) -> Dict:
    raw = open(os.path.join(OUT, rel), "rb").read()
    return {"path": rel, "bytes": len(raw), "sha256": sha256(raw)}


def main() -> None:
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    items: List[Dict] = []

    def add(item: Dict, fmt: str, details: Dict, files: List[str], byte_exact: bool = True) -> None:
        rec = {"id": item["id"], "format": fmt, "covers": item["covers"], "valid": "invalid" not in item}
        if "invalid" in item:
            rec["invalid_because"] = item["invalid"]
        rec["byte_exact"] = byte_exact
        rec["files"] = [file_record(f) for f in files]
        rec.update(details)
        items.append(rec)

    for g in SPEC["gguf"]:
        if "split" in g:
            shards = [build_gguf(g, part["metadata"], part["tensors"], os.path.join(OUT, f))
                      for part, f in zip(g["split"], g["files"])]
            add(g, "gguf", {"shards": shards}, g["files"])
        else:
            add(g, "gguf", build_gguf(g, g["metadata"], g["tensors"], os.path.join(OUT, g["file"])), [g["file"]])

    for s in SPEC["safetensors"]:
        if "shards" in s:
            shards, weight_map, total = [], {}, 0
            for k, (tensors, f) in enumerate(zip(s["shards"], s["files"])):
                shards.append(build_safetensors(s, tensors, s.get("metadata"), os.path.join(OUT, f)))
                for t in tensors:
                    weight_map[t["name"]] = os.path.basename(f)
                    total += numel(t["shape"]) * ITEM_SIZE[t["dtype"]]
            index = {"metadata": {"total_size": total}, "weight_map": dict(sorted(weight_map.items()))}
            write(os.path.join(OUT, s["files"][2]), (json.dumps(index, indent=2) + "\n").encode())
            add(s, "safetensors", {"shards": shards, "index": index}, s["files"])
        elif "adapter_config" in s:
            det = build_safetensors(s, s["tensors"], s.get("metadata"), os.path.join(OUT, s["files"][0]))
            write(os.path.join(OUT, s["files"][1]),
                  (json.dumps(s["adapter_config"], indent=2, sort_keys=True) + "\n").encode())
            add(s, "safetensors", {**det, "adapter_config": s["adapter_config"]}, s["files"])
        else:
            det = build_safetensors(s, s["tensors"], s.get("metadata"), os.path.join(OUT, s["file"]),
                                    order=s.get("header_order", "reference"))
            add(s, "safetensors", det, [s["file"]])

    npy_cache: Dict[str, Tuple[bytes, Dict]] = {}
    for n in SPEC["numpy"]:
        if n.get("kind") == "npz":
            members = [(nm + ".npy", npy_cache[m][0]) for m, nm in zip(n["members"], n["names"])]
            write(os.path.join(OUT, n["file"]), zip_archive(members, method=n["method"], zip64_local=True))
            add(n, "npz", {"method": n["method"], "members": [
                {"name": nm + ".npy", "same_as": m, "bytes": len(npy_cache[m][0]), "sha256": sha256(npy_cache[m][0])}
                for m, nm in zip(n["members"], n["names"])]}, [n["file"]])
        else:
            raw, info = npy_bytes(n)
            npy_cache[n["id"]] = (raw, info)
            write(os.path.join(OUT, n["file"]), raw)
            add(n, "npy", info, [n["file"]])

    for pt in SPEC["pytorch"]:
        add(pt, "pytorch-zip", build_pytorch(pt, os.path.join(OUT, pt["file"])), [pt["file"]])

    for q in SPEC["parquet"]["files"]:
        add(q, "parquet", build_parquet(q, SPEC["parquet"]["rows"], os.path.join(OUT, q["file"])), [q["file"]])

    for d in SPEC["sqlite"]:
        add(d, "sqlite", build_sqlite(d, os.path.join(OUT, d["file"])), [d["file"]])

    for j in SPEC["jsonl"]:
        if j["id"] == "j06-compressed":
            raw = open(os.path.join(OUT, "jsonl/j01-chatml-sft.jsonl"), "rb").read()
            write(os.path.join(OUT, j["files"][0]), gzip_bytes(raw))
            write(os.path.join(OUT, j["files"][1]), zstd_bytes(raw))
            add(j, "jsonl", {"decompresses_to": "j01-chatml-sft", "decompressed_sha256": sha256(raw)}, j["files"])
        else:
            add(j, "jsonl", build_jsonl(j), [j["file"]])

    h = SPEC["hf"]
    det = build_hf(h)
    add(h, "hf-model-folder", {"folder": h["dir"], "contents": det},
        [h["dir"] + "/" + k for k in sorted(det)])

    by_format: Dict[str, int] = {}
    for it in items:
        by_format[it["format"]] = by_format.get(it["format"], 0) + 1
    manifest = {
        "corpus": "model-edge (model weights, datasets and indexes; spec-built)",
        "item_count": len(items),
        "file_count": sum(len(it["files"]) for it in items),
        "by_format": dict(sorted(by_format.items())),
        "values_sha256": "SHA-256 of the decoded values in storage order as little-endian float64"
                         " (float and quantised types), int64 (signed), uint64 (unsigned) or uint8 (bool)",
        "items": items,
    }
    with open(os.path.join(ROOT, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"wrote {manifest['item_count']} items, {manifest['file_count']} files")


if __name__ == "__main__":
    main()
