#!/usr/bin/env python3
"""
verify_corpus.py: read every file of the model-edge corpus back and check it against
manifest.json. Prints one OK/BAD line per item, then ALL OK; exits 1 on any mismatch.

Usage:  python3 verify_corpus.py      (Python 3.12+, standard library only)

The readers here are written from the specifications and share no code with build_corpus.py:
GGUF (with Q8_0/Q4_0/Q4_K dequantisation), safetensors, NumPy .npy headers, PyTorch zip
checkpoints (through an allow-list unpickler that never imports anything), Parquet (Thrift
compact protocol, RLE/bit-packing hybrid, dictionary pages, Snappy and raw-block Zstandard
decoders), SQLite (a B-tree walker for the table pages, next to the sqlite3 module), JSON Lines.
zipfile, gzip and json are used as independent readers of what this repository wrote itself.
Negative fixtures must be rejected, for the reason the manifest gives.
"""

from __future__ import annotations

import ast
import binascii
import contextlib
import gzip
import hashlib
import io
import json
import os
import pathlib
import pickle
import sqlite3
import struct
import sys
import zipfile
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "formats")


class Bad(Exception):
    pass


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise Bad(msg)


def read(rel: str) -> bytes:
    with open(os.path.join(OUT, rel), "rb") as f:
        return f.read()


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def digest(kind: str, vals: List[Any]) -> str:
    if kind == "float":
        raw = struct.pack(f"<{len(vals)}d", *vals)
    elif kind == "int":
        raw = struct.pack(f"<{len(vals)}q", *vals)
    elif kind == "uint":
        raw = struct.pack(f"<{len(vals)}Q", *vals)
    else:
        raw = bytes(1 if v else 0 for v in vals)
    return sha(raw)


# ================================================================ element decoding

def half(b: bytes, e: str = "<") -> float:
    return struct.unpack(e + "e", b)[0]


def bf16(raw: bytes, e: str) -> List[float]:
    hs = struct.unpack(f"{e}{len(raw) // 2}H", raw)
    return [struct.unpack("<f", struct.pack("<I", h << 16))[0] for h in hs]


def fp8(byte: int, ebits: int, mbits: int) -> float:
    sign = -1.0 if byte & 0x80 else 1.0
    exp = (byte >> mbits) & ((1 << ebits) - 1)
    man = byte & ((1 << mbits) - 1)
    bias = (1 << (ebits - 1)) - 1
    if exp == 0:
        return sign * man / (1 << mbits) * 2.0 ** (1 - bias)
    return sign * (1 + man / (1 << mbits)) * 2.0 ** (exp - bias)


SIMPLE = {"F64": ("d", 8, "float"), "F32": ("f", 4, "float"), "F16": ("e", 2, "float"),
          "I8": ("b", 1, "int"), "I16": ("h", 2, "int"), "I32": ("i", 4, "int"), "I64": ("q", 8, "int"),
          "U8": ("B", 1, "uint"), "U16": ("H", 2, "uint"), "U32": ("I", 4, "uint"), "U64": ("Q", 8, "uint"),
          "BOOL": ("?", 1, "bool")}


def decode(dtype: str, raw: bytes, e: str = "<") -> Tuple[List[Any], str]:
    if dtype == "BF16":
        return bf16(raw, e), "float"
    if dtype == "F8_E4M3":
        return [fp8(b, 4, 3) for b in raw], "float"
    if dtype == "F8_E5M2":
        return [fp8(b, 5, 2) for b in raw], "float"
    code, size, kind = SIMPLE[dtype]
    check(len(raw) % size == 0, f"{dtype} data of {len(raw)} bytes")
    vals = list(struct.unpack(f"{e}{len(raw) // size}{code}", raw))
    if dtype == "BOOL":
        check(all(b in (0, 1) for b in raw), "BOOL byte other than 0/1")
    return vals, kind


def compare_values(where: str, vals: List[Any], kind: str, exp: Dict) -> None:
    check(digest(kind, vals) == exp["values_sha256"], f"{where}: decoded values differ")
    check(vals[:len(exp["values_head"])] == exp["values_head"], f"{where}: first values differ")


# ================================================================ GGUF

GGML = {0: ("F32", 1, 4), 1: ("F16", 1, 2), 2: ("Q4_0", 32, 18), 8: ("Q8_0", 32, 34), 12: ("Q4_K", 256, 144),
        24: ("I8", 1, 1), 25: ("I16", 1, 2), 26: ("I32", 1, 4), 27: ("I64", 1, 8), 28: ("F64", 1, 8),
        30: ("BF16", 1, 2)}
VT = ["uint8", "int8", "uint16", "int16", "uint32", "int32", "float32", "bool", "string", "array", "uint64",
      "int64", "float64"]
VF = {"uint8": "B", "int8": "b", "uint16": "H", "int16": "h", "uint32": "I", "int32": "i", "float32": "f",
      "bool": "?", "uint64": "Q", "int64": "q", "float64": "d"}


class Cursor:
    def __init__(self, data: bytes, e: str = "<", pos: int = 0) -> None:
        self.d, self.e, self.p = data, e, pos

    def take(self, n: int) -> bytes:
        check(self.p + n <= len(self.d), f"read past the end at {self.p} (+{n}) of {len(self.d)}")
        b = self.d[self.p:self.p + n]
        self.p += n
        return b

    def un(self, fmt: str) -> Any:
        return struct.unpack(self.e + fmt, self.take(struct.calcsize(self.e + fmt)))[0]


def gguf_value(c: Cursor, t: int) -> Tuple[str, Any]:
    name = VT[t]
    if name == "string":
        n = c.un("Q")
        return "string", c.take(n).decode("utf-8")
    if name == "array":
        sub = c.un("I")
        n = c.un("Q")
        items = [gguf_value(c, sub) for _ in range(n)]
        if VT[sub] == "array":
            return "array:array", [[st, v] for st, v in items]
        return "array:" + VT[sub], [v for _, v in items]
    v = c.un(VF[name])
    if name == "bool":
        check(c.d[c.p - 1] in (0, 1), "bool byte other than 0/1")
    return name, v


def dequant(tname: str, raw: bytes) -> List[float]:
    vals: List[float] = []
    if tname == "Q8_0":
        for b in range(0, len(raw), 34):
            d = half(raw[b:b + 2])
            vals += [d * q for q in struct.unpack("<32b", raw[b + 2:b + 34])]
    elif tname == "Q4_0":
        for b in range(0, len(raw), 18):
            d = half(raw[b:b + 2])
            qs = raw[b + 2:b + 18]
            vals += [((x & 0xF) - 8) * d for x in qs] + [((x >> 4) - 8) * d for x in qs]
    else:  # Q4_K, after ggml-quants.c dequantize_row_q4_K / get_scale_min_k4
        for b in range(0, len(raw), 144):
            d, dmin = half(raw[b:b + 2]), half(raw[b + 2:b + 4])
            sc, qs = raw[b + 4:b + 16], raw[b + 16:b + 144]

            def scale_min(j: int) -> Tuple[int, int]:
                if j < 4:
                    return sc[j] & 63, sc[j + 4] & 63
                return (sc[j + 4] & 0xF) | ((sc[j - 4] >> 6) << 4), (sc[j + 4] >> 4) | ((sc[j] >> 6) << 4)

            for pair in range(4):
                q = qs[32 * pair:32 * pair + 32]
                s1, m1 = scale_min(2 * pair)
                s2, m2 = scale_min(2 * pair + 1)
                vals += [d * s1 * (x & 0xF) - dmin * m1 for x in q]
                vals += [d * s2 * (x >> 4) - dmin * m2 for x in q]
    return vals


def read_gguf(data: bytes) -> Dict:
    check(data[:4] == b"GGUF", "magic is not GGUF")
    ver_le = struct.unpack("<I", data[4:8])[0]
    e = "<" if ver_le < 0x10000 else ">"
    c = Cursor(data, e, 4)
    version = c.un("I")
    check(version == 3, f"version {version}")
    n_t, n_kv = c.un("Q"), c.un("Q")
    meta = []
    for _ in range(n_kv):
        klen = c.un("Q")
        key = c.take(klen).decode("utf-8")
        vtype, value = gguf_value(c, c.un("I"))
        meta.append({"key": key, "type": vtype, "value": value})
    align = next((m["value"] for m in meta if m["key"] == "general.alignment"), 32)
    infos = []
    for _ in range(n_t):
        nlen = c.un("Q")
        name = c.take(nlen).decode("utf-8")
        nd = c.un("I")
        ne = [c.un("Q") for _ in range(nd)]
        t = c.un("I")
        off = c.un("Q")
        infos.append((name, ne, t, off))
    out = {"version": version, "endian": "little" if e == "<" else "big", "alignment": align,
           "metadata": meta, "tensors": []}
    if not infos:
        check(c.p == len(data), "bytes after the metadata of a tensor-less file")
        out["data_offset"] = None
        return out
    start = c.p + (-c.p) % align
    out["data_offset"] = start
    for name, ne, t, off in infos:
        check(t in GGML, f"unknown ggml type {t}")
        tname, blk, bsize = GGML[t]
        n = 1
        for x in ne:
            n *= x
        check(n % blk == 0, f"{name}: {n} elements not a multiple of the block size")
        nbytes = n // blk * bsize
        check(off % align == 0, f"{name}: offset {off} is not a multiple of the alignment {align}")
        raw = data[start + off:start + off + nbytes]
        check(len(raw) == nbytes, f"{name}: data truncated ({len(raw)} of {nbytes} bytes)")
        if tname in ("Q8_0", "Q4_0", "Q4_K"):
            vals, kind = dequant(tname, raw), "float"
        else:
            vals, kind = decode(tname, raw, e)
        out["tensors"].append({"name": name, "ggml_type": tname, "ggml_type_id": t, "ne": ne, "offset": off,
                               "nbytes": nbytes, "_vals": vals, "_kind": kind})
    return out


def same_meta(got: List[Dict], exp: List[Dict]) -> None:
    check(len(got) == len(exp), "metadata count")
    for g, x in zip(got, exp):
        check(g["key"] == x["key"] and g["type"] == x["type"], f"metadata {x['key']}: key/type")
        gv, xv = g["value"], x["value"]
        if x["type"] == "float32":
            gv, xv = struct.pack("<f", gv), struct.pack("<f", xv)
        elif x["type"] == "array:float32":
            gv, xv = [struct.pack("<f", v) for v in gv], [struct.pack("<f", v) for v in xv]
        check(gv == xv, f"metadata {x['key']}: value {g['value']!r} != {x['value']!r}")


def verify_gguf_one(data: bytes, exp: Dict) -> None:
    got = read_gguf(data)
    for k in ("version", "endian", "alignment", "data_offset"):
        check(got[k] == exp[k], f"{k}: {got[k]} != {exp[k]}")
    same_meta(got["metadata"], exp["metadata"])
    check(len(got["tensors"]) == len(exp["tensors"]), "tensor count")
    for g, x in zip(got["tensors"], exp["tensors"]):
        for k in ("name", "ggml_type", "ggml_type_id", "ne", "offset", "nbytes"):
            check(g[k] == x[k], f"tensor {x['name']}: {k} {g[k]} != {x[k]}")
        compare_values(f"tensor {x['name']}", g["_vals"], g["_kind"], x)
    # tensor regions must not overlap
    spans = sorted((t["offset"], t["offset"] + t["nbytes"]) for t in got["tensors"])
    check(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])), "tensor data overlaps")


def verify_gguf(it: Dict) -> None:
    if "shards" in it:
        for f, exp in zip(it["files"], it["shards"]):
            verify_gguf_one(read(f["path"]), exp)
        counts = {m["key"]: m["value"] for m in it["shards"][0]["metadata"]}
        check(sum(len(s["tensors"]) for s in it["shards"]) == counts["split.tensors.count"], "split tensor count")
        return
    data = read(it["files"][0]["path"])
    if not it["valid"]:
        try:
            read_gguf(data)
        except Bad as ex:
            reason = str(ex)
            want = "truncated" if "truncated" in it["id"] else "not a multiple of the alignment"
            check(want in reason, f"rejected, but for another reason: {reason}")
            return
        raise Bad("invalid file was accepted")
    verify_gguf_one(data, it)


# ================================================================ safetensors

ST_SIZE = {"F64": 8, "F32": 4, "F16": 2, "BF16": 2, "F8_E4M3": 1, "F8_E5M2": 1, "I8": 1, "I16": 2, "I32": 4,
           "I64": 8, "U8": 1, "U16": 2, "U32": 4, "U64": 8, "BOOL": 1}


def read_safetensors(data: bytes) -> Dict:
    check(len(data) >= 8, "shorter than the length prefix")
    n = struct.unpack("<Q", data[:8])[0]
    check(8 + n <= len(data), f"header length {n} runs past the end of the file")
    hraw = data[8:8 + n]
    check(hraw[:1] == b"{", "header does not start with '{'")
    hdr = json.loads(hraw.decode("utf-8").rstrip(" "))
    buf = data[8 + n:]
    meta = hdr.pop("__metadata__", None)
    spans = []
    tensors = {}
    for name, info in hdr.items():
        b, e = info["data_offsets"]
        count = 1
        for d in info["shape"]:
            count *= d
        check(e - b == count * ST_SIZE[info["dtype"]], f"{name}: size does not match dtype and shape")
        spans.append((b, e, name))
        vals, kind = decode(info["dtype"], buf[b:e])
        tensors[name] = {"dtype": info["dtype"], "shape": info["shape"], "data_offsets": [b, e],
                         "_vals": vals, "_kind": kind}
    spans.sort()
    pos = 0
    for b, e, name in spans:
        check(b == pos, f"{name}: data_offsets {b} leave a hole or overlap (expected {pos})")
        pos = e
    check(pos == len(buf), f"buffer has {len(buf) - pos} bytes no tensor covers")
    return {"metadata": meta, "header_bytes": n, "tensors": tensors}


def verify_st_one(data: bytes, exp: Dict) -> None:
    got = read_safetensors(data)
    check(got["header_bytes"] == exp["header_bytes"], "header length")
    check(got["header_bytes"] % 8 == 0, "header not padded to a multiple of 8")
    check(got["metadata"] == exp["metadata"], "metadata")
    check(len(got["tensors"]) == len(exp["tensors"]), "tensor count")
    for x in exp["tensors"]:
        g = got["tensors"].get(x["name"])
        check(g is not None, f"tensor {x['name']} missing")
        for k in ("dtype", "shape", "data_offsets"):
            check(g[k] == x[k], f"{x['name']}: {k}")
        compare_values(x["name"], g["_vals"], g["_kind"], x)


def verify_safetensors(it: Dict) -> None:
    files = {f["path"]: f for f in it["files"]}
    if "shards" in it:
        paths = [p for p in files if p.endswith(".safetensors")]
        for p, exp in zip(paths, it["shards"]):
            verify_st_one(read(p), exp)
        index = json.loads(read([p for p in files if p.endswith(".json")][0]))
        check(index == it["index"], "index.json")
        total = 0
        for p, exp in zip(paths, it["shards"]):
            for t in exp["tensors"]:
                check(index["weight_map"][t["name"]] == os.path.basename(p), f"weight_map for {t['name']}")
                total += t["data_offsets"][1] - t["data_offsets"][0]
        check(total == index["metadata"]["total_size"], "total_size")
        return
    data = read(it["files"][0]["path"])
    if not it["valid"]:
        try:
            read_safetensors(data)
        except Bad as ex:
            want = "runs past the end" if "too-long" in it["id"] else "hole or overlap"
            check(want in str(ex), f"rejected, but for another reason: {ex}")
            return
        raise Bad("invalid file was accepted")
    verify_st_one(data, it)
    if "adapter_config" in it:
        cfg = json.loads(read(it["files"][1]["path"]))
        check(cfg == it["adapter_config"], "adapter_config.json")
        names = [t["name"] for t in it["tensors"]]
        for mod in cfg["target_modules"]:
            check(any(f".{mod}.lora_A." in n for n in names) and any(f".{mod}.lora_B." in n for n in names),
                  f"no lora_A/lora_B pair for {mod}")


# ================================================================ NumPy

def read_npy(data: bytes) -> Tuple[Dict, bytes, List[int]]:
    check(data[:6] == b"\x93NUMPY", "magic")
    major, minor = data[6], data[7]
    if major == 1:
        hlen, start = struct.unpack("<H", data[8:10])[0], 10
    else:
        hlen, start = struct.unpack("<I", data[8:12])[0], 12
    raw = data[start:start + hlen]
    check(raw.endswith(b"\n"), "header does not end in a newline")
    check((start + hlen) % 64 == 0, "data not 64-byte aligned")
    hdr = ast.literal_eval(raw.decode("utf-8" if major >= 3 else "latin-1"))
    check(set(hdr) == {"descr", "fortran_order", "shape"}, "header keys")
    return hdr, data[start + hlen:], [major, minor]


def npy_values(hdr: Dict, body: bytes, exp: Dict) -> None:
    descr, shape = hdr["descr"], list(hdr["shape"])
    count = 1
    for d in shape:
        count *= d
    if isinstance(descr, list):
        recs = []
        size = sum({"<i4": 4, "<f8": 8, "|S4": 4, "<i2": 2}[d] for _, d in descr)
        check(len(body) == size * count, "record data size")
        for r in range(count):
            p = r * size
            rec = []
            for _, d in descr:
                if d == "|S4":
                    rec.append(body[p:p + 4].rstrip(b"\0").decode("ascii"))
                    p += 4
                else:
                    code = {"<i4": "<i", "<f8": "<d", "<i2": "<h"}[d]
                    rec.append(struct.unpack(code, body[p:p + struct.calcsize(code)])[0])
                    p += struct.calcsize(code)
            recs.append(rec)
        check(recs == exp["records"], "records")
        return
    if descr.startswith("<U"):
        width = int(descr[2:]) * 4
        strs = [body[k * width:(k + 1) * width].decode("utf-32-le").rstrip("\0") for k in range(count)]
        check(strs == exp["strings"], "strings")
        return
    e = ">" if descr[0] == ">" else "<"
    kind = descr[1:]
    if kind == "c8":
        vals = list(struct.unpack(f"<{2 * count}f", body))
        check(digest("float", vals) == exp["values_sha256"], "complex values")
        return
    dt = {"f4": "F32", "f8": "F64", "f2": "F16", "i4": "I32", "i8": "I64", "b1": "BOOL"}[kind]
    vals, k = decode(dt, body, e)
    if hdr["fortran_order"]:
        rows, cols = shape
        vals = [vals[c * rows + r] for r in range(rows) for c in range(cols)]
    check(len(vals) == count, "element count")
    if count:
        compare_values("array", vals, k, exp)
    else:
        check(body == b"", "data after an empty array")


def verify_npy(it: Dict) -> None:
    data = read(it["files"][0]["path"])
    hdr, body, ver = read_npy(data)
    check(ver == it["version"], "format version")
    check(hdr["descr"] == (it["descr"] if isinstance(it["descr"], str) else [tuple(x) for x in it["descr"]]),
          "descr")
    check(list(hdr["shape"]) == it["shape"], "shape")
    check(hdr["fortran_order"] == it["fortran_order"], "fortran_order")
    npy_values(hdr, body, it)


def verify_npz(it: Dict, by_id: Dict[str, Dict]) -> None:
    data = read(it["files"][0]["path"])
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        check(z.testzip() is None, "zip CRC")
        names = z.namelist()
        check(names == [m["name"] for m in it["members"]], "member names")
        for m in it["members"]:
            raw = z.read(m["name"])
            check(sha(raw) == m["sha256"], f"{m['name']} bytes")
            check(raw == read(by_id[m["same_as"]]["files"][0]["path"]), f"{m['name']} != {m['same_as']}")
            info = z.getinfo(m["name"])
            check(info.compress_type == (8 if it["method"] == "deflate" else 0), "compression method")
    # numpy's force_zip64: every local header carries a Zip64 extra and 0xFFFFFFFF sizes
    pos = 0
    for _ in it["members"]:
        sig, _v, _f, _m, _t, _d, _c, cs, us, nl, el = struct.unpack("<IHHHHHIIIHH", data[pos:pos + 30])
        check(sig == 0x04034B50, "local header signature")
        extra = data[pos + 30 + nl:pos + 30 + nl + el]
        check(cs == us == 0xFFFFFFFF and extra[:2] == b"\x01\x00", "local header without Zip64 extra")
        _, _, usize, csize = struct.unpack("<HHQQ", extra[:20])
        pos += 30 + nl + el + csize


# ================================================================ PyTorch

class Storage:
    def __init__(self, dtype: str, raw: bytes) -> None:
        self.dtype, self.raw = dtype, raw


class TensorRef:
    def __init__(self, storage: Storage, offset: int, size: tuple, stride: tuple, requires_grad: bool) -> None:
        self.storage, self.offset, self.size, self.stride = storage, offset, list(size), list(stride)
        self.requires_grad = requires_grad


STORAGE_TYPES = {"FloatStorage": "F32", "HalfStorage": "F16", "BFloat16Storage": "BF16", "LongStorage": "I64"}


class StorageType:
    def __init__(self, dtype: str) -> None:
        self.dtype = dtype


class RefusedGlobal(Bad):
    pass


def rebuild(storage: Storage, offset: int, size: tuple, stride: tuple, requires_grad: bool, hooks: Any) -> TensorRef:
    return TensorRef(storage, offset, size, stride, requires_grad)


class AllowListUnpickler(pickle.Unpickler):
    """Resolves only the globals a tensor state dict needs, to local stand-ins; imports nothing."""

    def __init__(self, f: Any, z: zipfile.ZipFile, prefix: str) -> None:
        super().__init__(f)
        self.z, self.prefix = z, prefix

    def find_class(self, module: str, name: str) -> Any:
        if (module, name) == ("collections", "OrderedDict"):
            return dict
        if (module, name) == ("torch._utils", "_rebuild_tensor_v2"):
            return rebuild
        if module == "torch" and name in STORAGE_TYPES:
            return StorageType(STORAGE_TYPES[name])
        raise RefusedGlobal(f"refused global {module}.{name}")

    def persistent_load(self, pid: Any) -> Storage:
        kind, stype, key, location, numel_ = pid
        check(kind == "storage" and location == "cpu", f"persistent id {pid}")
        raw = self.z.read(f"{self.prefix}data/{key}")
        check(len(raw) == numel_ * ST_SIZE[stype.dtype], f"storage {key} size")
        return Storage(stype.dtype, raw)


def tensor_view(t: TensorRef) -> List[Any]:
    vals, _ = decode(t.storage.dtype, t.storage.raw)
    out: List[Any] = []

    def rec(dim: int, base: int) -> None:
        if dim == len(t.size):
            out.append(vals[base])
            return
        for i in range(t.size[dim]):
            rec(dim + 1, base + i * t.stride[dim])

    rec(0, t.offset)
    return out


def verify_pytorch(it: Dict) -> None:
    data = read(it["files"][0]["path"])
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        check(z.testzip() is None, "zip CRC")
        check(z.namelist() == it["records"], "record names")
        prefix = it["archive_prefix"]
        check(z.read(prefix + "byteorder") == b"little", "byteorder")
        check(z.read(prefix + "version") == b"3\n", "version record")
        for info in z.infolist():
            check(info.compress_type == 0, f"{info.filename} is compressed")
            lh = data[info.header_offset:info.header_offset + 30]
            nl, el = struct.unpack("<HH", lh[26:30])
            check((info.header_offset + 30 + nl + el) % 64 == 0, f"{info.filename} data not 64-byte aligned")
        up = AllowListUnpickler(io.BytesIO(z.read(prefix + "data.pkl")), z, prefix)
        if not it["valid"]:
            try:
                up.load()
            except RefusedGlobal as ex:
                check("builtins.print" in str(ex), f"refused another global: {ex}")
                return
            raise Bad("unsafe pickle was accepted")
        sd = up.load()
    check(list(sd) == [t["name"] for t in it["tensors"]], "state dict keys")
    for x in it["tensors"]:
        t = sd[x["name"]]
        check(isinstance(t, TensorRef), f"{x['name']} is not a tensor")
        check(t.storage.dtype == x["dtype"] and t.size == x["size"] and t.stride == x["stride"]
              and t.offset == x["storage_offset"] and t.requires_grad is False, f"{x['name']} layout")
        vals = tensor_view(t)
        kind = "float" if x["dtype"] in ("F32", "F16", "BF16") else "int"
        compare_values(x["name"], vals, kind, x)


# ================================================================ Parquet

class ThriftReader:
    def __init__(self, data: bytes, pos: int = 0) -> None:
        self.d, self.p = data, pos

    def byte(self) -> int:
        b = self.d[self.p]
        self.p += 1
        return b

    def varint(self) -> int:
        shift, out = 0, 0
        while True:
            b = self.byte()
            out |= (b & 0x7F) << shift
            if not b & 0x80:
                return out
            shift += 7

    def zz(self) -> int:
        n = self.varint()
        return (n >> 1) ^ -(n & 1)

    def value(self, t: int) -> Any:
        if t in (1, 2):
            return t == 1
        if t == 3:
            return self.byte()
        if t in (4, 5, 6):
            return self.zz()
        if t == 7:
            v = struct.unpack("<d", self.d[self.p:self.p + 8])[0]
            self.p += 8
            return v
        if t == 8:
            n = self.varint()
            v = self.d[self.p:self.p + n]
            self.p += n
            return v
        if t == 9:
            h = self.byte()
            n, et = h >> 4, h & 0xF
            if n == 15:
                n = self.varint()
            if et in (1, 2):
                return [self.byte() == 1 for _ in range(n)]
            return [self.value(et) for _ in range(n)]
        if t == 12:
            return self.struct()
        raise Bad(f"thrift type {t}")

    def struct(self) -> Dict[int, Any]:
        out, last = {}, 0
        while True:
            h = self.byte()
            if h == 0:
                return out
            delta, t = h >> 4, h & 0xF
            fid = last + delta if delta else self.zz()
            out[fid] = self.value(t)
            last = fid


def snappy_decode(data: bytes) -> bytes:
    p, n, shift = 0, 0, 0
    while True:
        b = data[p]
        p += 1
        n |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            break
    out = bytearray()
    while p < len(data):
        tag = data[p]
        p += 1
        kind = tag & 3
        if kind == 0:
            ln = tag >> 2
            if ln >= 60:
                extra = ln - 59
                ln = int.from_bytes(data[p:p + extra], "little")
                p += extra
            ln += 1
            out += data[p:p + ln]
            p += ln
            continue
        if kind == 1:
            ln, off = ((tag >> 2) & 7) + 4, ((tag >> 5) << 8) | data[p]
            p += 1
        elif kind == 2:
            ln, off = (tag >> 2) + 1, struct.unpack("<H", data[p:p + 2])[0]
            p += 2
        else:
            ln, off = (tag >> 2) + 1, struct.unpack("<I", data[p:p + 4])[0]
            p += 4
        check(0 < off <= len(out), "snappy copy offset out of range")
        for _ in range(ln):
            out.append(out[-off])
    check(len(out) == n, "snappy length")
    return bytes(out)


M64 = (1 << 64) - 1
XP = (11400714785074694791, 14029467366897019727, 1609587929392839161, 9650029242287828579,
      2870177450012600261)


def xxh64(data: bytes) -> int:
    """XXH64 with seed 0, from the xxHash specification (doc/xxhash_spec.md)."""
    p1, p2, p3, p4, p5 = XP

    def rotl(x: int, r: int) -> int:
        return ((x << r) | (x >> (64 - r))) & M64

    def round_(acc: int, lane: int) -> int:
        return rotl((acc + lane * p2) & M64, 31) * p1 & M64

    n, i = len(data), 0
    if n >= 32:
        acc = [(p1 + p2) & M64, p2, 0, (-p1) & M64]
        while i + 32 <= n:
            acc = [round_(acc[k], int.from_bytes(data[i + 8 * k:i + 8 * k + 8], "little")) for k in range(4)]
            i += 32
        h = (rotl(acc[0], 1) + rotl(acc[1], 7) + rotl(acc[2], 12) + rotl(acc[3], 18)) & M64
        for a in acc:
            h = ((h ^ round_(0, a)) * p1 + p4) & M64
    else:
        h = p5
    h = (h + n) & M64
    while i + 8 <= n:
        h = (rotl(h ^ round_(0, int.from_bytes(data[i:i + 8], "little")), 27) * p1 + p4) & M64
        i += 8
    if i + 4 <= n:
        h = (rotl(h ^ (int.from_bytes(data[i:i + 4], "little") * p1 & M64), 23) * p2 + p3) & M64
        i += 4
    for b in data[i:]:
        h = (rotl(h ^ (b * p5 & M64), 11) * p1) & M64
    h = ((h ^ (h >> 33)) * p2) & M64
    h = ((h ^ (h >> 29)) * p3) & M64
    return h ^ (h >> 32)


def zstd_decode(data: bytes) -> bytes:
    """Frames with raw and RLE blocks only (what this corpus writes); the checksum is checked with
    own XXH64. Python 3.14's compression.zstd reads them too, when present."""
    try:
        from compression import zstd  # type: ignore[import-not-found]
        lib = zstd.decompress(data)
    except ImportError:
        lib = None
    check(data[:4] == b"\x28\xb5\x2f\xfd", "zstd magic")
    fhd = data[4]
    fcs_flag, single, has_ck = fhd >> 6, (fhd >> 5) & 1, (fhd >> 2) & 1
    p = 5 + (0 if single else 1)
    p += [1 if single else 0, 2, 4, 8][fcs_flag]
    out = bytearray()
    while True:
        h = int.from_bytes(data[p:p + 3], "little")
        p += 3
        last, btype, size = h & 1, (h >> 1) & 3, h >> 3
        if btype == 0:
            out += data[p:p + size]
            p += size
        elif btype == 1:
            out += bytes([data[p]]) * size
            p += 1
        else:
            raise Bad("compressed zstd block: not expected in this corpus")
        if last:
            break
    if has_ck:
        check(struct.unpack("<I", data[p:p + 4])[0] == xxh64(bytes(out)) & 0xFFFFFFFF, "zstd checksum")
    check(lib is None or lib == bytes(out), "compression.zstd disagrees")
    return bytes(out)


def pq_decompress(codec: int, data: bytes, size: int) -> bytes:
    if codec == 0:
        out = data
    elif codec == 1:
        out = snappy_decode(data)
    elif codec == 2:
        out = gzip.decompress(data)
    elif codec == 6:
        out = zstd_decode(data)
    else:
        raise Bad(f"codec {codec}")
    check(len(out) == size, "uncompressed page size")
    return out


def hybrid(data: bytes, width: int, count: int) -> List[int]:
    """RLE/bit-packing hybrid decoder."""
    r = ThriftReader(data)
    out: List[int] = []
    nbytes = (width + 7) // 8
    while len(out) < count:
        h = r.varint()
        if h & 1:
            groups = h >> 1
            raw = data[r.p:r.p + groups * width]
            r.p += groups * width
            acc = int.from_bytes(raw, "little")
            for k in range(groups * 8):
                out.append((acc >> (k * width)) & ((1 << width) - 1))
        else:
            v = int.from_bytes(data[r.p:r.p + nbytes], "little")
            r.p += nbytes
            out += [v] * (h >> 1)
    return out[:count]


def plain_decode(ptype: int, data: bytes, count: int) -> List[Any]:
    if ptype == 2:
        return list(struct.unpack(f"<{count}q", data[:8 * count]))
    if ptype == 1:
        return list(struct.unpack(f"<{count}i", data[:4 * count]))
    if ptype == 5:
        return list(struct.unpack(f"<{count}d", data[:8 * count]))
    if ptype == 0:
        return [bool(data[k // 8] >> (k % 8) & 1) for k in range(count)]
    out, p = [], 0
    for _ in range(count):
        n = struct.unpack("<I", data[p:p + 4])[0]
        out.append(data[p + 4:p + 4 + n].decode("utf-8"))
        p += 4 + n
    return out


def read_parquet(data: bytes) -> Dict:
    check(data[:4] == b"PAR1" and data[-4:] == b"PAR1", "PAR1 magic")
    flen = struct.unpack("<I", data[-8:-4])[0]
    fmd = ThriftReader(data, len(data) - 8 - flen).struct()
    schema = fmd[2]
    leaves = [s for s in schema[1:] if 5 not in s]
    result: Dict[str, Any] = {"num_rows": fmd[3], "kv": {k[1].decode(): k[2].decode() for k in fmd.get(5, [])},
                              "columns": {}, "row_groups": [], "codecs": set(), "page_types": set(), "crc": set()}
    for rg in fmd[4]:
        result["row_groups"].append(rg[3])
        for cc in rg[1]:
            md = cc[3]
            path = ".".join(p.decode() for p in md[3])
            leaf = next(s for s in leaves if s[4].decode() == md[3][-1].decode())
            max_def = sum(1 for s in schema[1:] if s.get(3) in (1, 2) and s[4] in md[3])
            max_rep = sum(1 for s in schema[1:] if s.get(3) == 2 and s[4] in md[3])
            codec = md[4]
            result["codecs"].add(codec)
            pos = md.get(11, md[9])
            dictionary = None
            values_left = md[5]
            col = result["columns"].setdefault(path, {"values": [], "defs": [], "reps": []})
            chunk_start = pos
            uncompressed_total = 0
            check(cc.get(2, pos) == pos, f"{path}: file_offset")
            while values_left > 0:
                tr = ThriftReader(data, pos)
                ph = tr.struct()
                body = data[tr.p:tr.p + ph[3]]
                uncompressed_total += tr.p - pos + ph[2]
                pos = tr.p + ph[3]
                result["page_types"].add(ph[1])
                if 4 in ph:
                    result["crc"].add(True)
                    check((binascii.crc32(body) - (1 << 32) if binascii.crc32(body) >= 1 << 31
                           else binascii.crc32(body)) == ph[4], f"{path}: page CRC")
                if ph[1] == 2:
                    raw = pq_decompress(codec, body, ph[2])
                    dictionary = plain_decode(md[1], raw, ph[7][1])
                    continue
                if ph[1] == 0:
                    dp = ph[5]
                    n = dp[1]
                    raw = pq_decompress(codec, body, ph[2])
                    p = 0
                    reps = defs = None
                    if max_rep:
                        ln = struct.unpack("<I", raw[p:p + 4])[0]
                        reps = hybrid(raw[p + 4:p + 4 + ln], max_rep.bit_length(), n)
                        p += 4 + ln
                    if max_def:
                        ln = struct.unpack("<I", raw[p:p + 4])[0]
                        defs = hybrid(raw[p + 4:p + 4 + ln], max_def.bit_length(), n)
                        p += 4 + ln
                    enc, vbytes = dp[2], raw[p:]
                else:  # DATA_PAGE_V2
                    dp = ph[8]
                    n = dp[1]
                    dl, rl = dp[5], dp[6]
                    reps = hybrid(body[:rl], max_rep.bit_length(), n) if max_rep else None
                    defs = hybrid(body[rl:rl + dl], max_def.bit_length(), n) if max_def else None
                    vb = body[rl + dl:]
                    vbytes = pq_decompress(codec, vb, ph[2] - rl - dl) if dp.get(7, True) else vb
                    enc = dp[4]
                    check(dp[2] == (sum(1 for d in defs if d < max_def) if defs else 0), "v2 num_nulls")
                present = sum(1 for d in defs if d == max_def) if defs is not None else n
                if enc == 8:
                    width = vbytes[0]
                    idx = hybrid(vbytes[1:], width, present)
                    vals = [dictionary[k] for k in idx]
                else:
                    vals = plain_decode(md[1], vbytes, present)
                col["values"] += vals
                col["defs"] += defs if defs is not None else [max_def] * n
                col["reps"] += reps if reps is not None else [0] * n
                col["max_def"] = max_def
                values_left -= n
            check(values_left == 0, f"{path}: num_values")
            check(pos - chunk_start == md[7], f"{path}: total_compressed_size {md[7]} != {pos - chunk_start}")
            check(uncompressed_total == md[6], f"{path}: total_uncompressed_size {md[6]} != {uncompressed_total}")
    return result


def verify_parquet(it: Dict) -> None:
    got = read_parquet(read(it["files"][0]["path"]))
    check(got["num_rows"] == it["num_rows"], "num_rows")
    codec_id = {"UNCOMPRESSED": 0, "SNAPPY": 1, "GZIP": 2, "ZSTD": 6}[it["codec"]]
    check(got["codecs"] == {codec_id}, "codec")
    if "repetition_levels" in it:
        col = got["columns"]["numbers.list.element"]
        check(col["reps"] == it["repetition_levels"] and col["defs"] == it["definition_levels"], "levels")
        rows: List[Any] = []
        vi = iter(col["values"])
        for r, d in zip(col["reps"], col["defs"]):
            if r == 0:
                rows.append(None if d == 0 else [])
            if d >= 2:
                rows[-1].append(next(vi) if d == 3 else None)
        ids = got["columns"]["id"]["values"]
        check([[i, lst] for i, lst in zip(ids, rows)] == it["rows"], "rows")
        return
    check(got["row_groups"] == it["row_groups"], "row groups")
    check(got["kv"] == it["key_value_metadata"], "key-value metadata")
    check(bool(got["crc"]) == it["page_crc"], "page CRC presence")
    check((3 in got["page_types"]) == (it["page_version"] == "v2"), "page version")
    check((2 in got["page_types"]) == bool(it["dictionary_columns"]), "dictionary pages")
    names = [c["name"] for c in it["columns"]]
    for ci, name in enumerate(names):
        col = got["columns"][name]
        vi = iter(col["values"])
        vals = [next(vi) if d == col["max_def"] else None for d in col["defs"]]
        check(vals == [r[ci] for r in it["rows"]], f"column {name}")


# ================================================================ SQLite

def sqlite_varint(b: bytes, p: int) -> Tuple[int, int]:
    v = 0
    for k in range(8):
        c = b[p + k]
        v = (v << 7) | (c & 0x7F)
        if not c & 0x80:
            return v, p + k + 1
    return (v << 8) | b[p + 8], p + 9


class SqliteFile:
    """A reader for table B-trees: enough to walk sqlite_schema and a rowid table, follow
    overflow chains and decode records, written from sqlite.org/fileformat.html."""

    def __init__(self, data: bytes) -> None:
        check(data[:16] == b"SQLite format 3\0", "SQLite magic")
        self.d = data
        ps = struct.unpack(">H", data[16:18])[0]
        self.ps = 65536 if ps == 1 else ps
        self.usable = self.ps - data[20]
        self.enc = struct.unpack(">I", data[56:60])[0]
        check(len(data) == self.ps * struct.unpack(">I", data[28:32])[0], "file size != page_size * page_count")

    def page(self, n: int) -> Tuple[bytes, int]:
        return self.d[(n - 1) * self.ps:n * self.ps], (100 if n == 1 else 0)

    def payload(self, pg: bytes, p: int, size: int) -> bytes:
        u = self.usable
        x = u - 35
        if size <= x:
            return pg[p:p + size]
        m = ((u - 12) * 32 // 255) - 23
        k = m + (size - m) % (u - 4)
        local = k if k <= x else m
        out = bytearray(pg[p:p + local])
        nxt = struct.unpack(">I", pg[p + local:p + local + 4])[0]
        while len(out) < size:
            check(nxt != 0, "overflow chain ends early")
            op, _ = self.page(nxt)
            nxt = struct.unpack(">I", op[:4])[0]
            out += op[4:4 + min(u - 4, size - len(out))]
        return bytes(out)

    def rows(self, root: int) -> List[Tuple[int, List[Any]]]:
        out: List[Tuple[int, List[Any]]] = []
        pg, h = self.page(root)
        kind = pg[h]
        ncells = struct.unpack(">H", pg[h + 3:h + 5])[0]
        hdr_len = 12 if kind == 5 else 8
        ptrs = [struct.unpack(">H", pg[h + hdr_len + 2 * i:h + hdr_len + 2 * i + 2])[0] for i in range(ncells)]
        if kind == 5:
            for cp in ptrs:
                out += self.rows(struct.unpack(">I", pg[cp:cp + 4])[0])
            out += self.rows(struct.unpack(">I", pg[h + 8:h + 12])[0])
            return out
        check(kind == 13, f"page {root} is not a table B-tree page (type {kind})")
        for cp in ptrs:
            size, p = sqlite_varint(pg, cp)
            rowid, p = sqlite_varint(pg, p)
            out.append((rowid, self.record(self.payload(pg, p, size))))
        return out

    def record(self, rec: bytes) -> List[Any]:
        hlen, p = sqlite_varint(rec, 0)
        types = []
        while p < hlen:
            t, p = sqlite_varint(rec, p)
            types.append(t)
        vals, q = [], hlen
        for t in types:
            if t == 0:
                vals.append(None)
            elif 1 <= t <= 6:
                n = [1, 2, 3, 4, 6, 8][t - 1]
                vals.append(int.from_bytes(rec[q:q + n], "big", signed=True))
                q += n
            elif t == 7:
                vals.append(struct.unpack(">d", rec[q:q + 8])[0])
                q += 8
            elif t in (8, 9):
                vals.append(t - 8)
            elif t >= 12 and t % 2 == 0:
                n = (t - 12) // 2
                vals.append(rec[q:q + n])
                q += n
            else:
                n = (t - 13) // 2
                vals.append(rec[q:q + n].decode({1: "utf-8", 2: "utf-16-le", 3: "utf-16-be"}[self.enc]))
                q += n
        return vals


def verify_sqlite(it: Dict) -> None:
    data = read(it["files"][0]["path"])
    sf = SqliteFile(data)
    h = it["header"]
    check(sf.ps == h["page_size"], "page size")
    hdr = {k: struct.unpack(">I", data[o:o + 4])[0] for k, o in
           (("page_count", 28), ("freelist_trunk", 32), ("freelist_count", 36), ("schema_format", 44),
            ("autovacuum_largest_root", 52), ("user_version", 60), ("incremental_vacuum", 64),
            ("application_id", 68))}
    for k, v in hdr.items():
        check(v == h[k], f"header {k}: {v} != {h[k]}")
    check({1: "UTF-8", 2: "UTF-16le", 3: "UTF-16be"}[sf.enc] == h["text_encoding"], "text encoding")
    schema = sf.rows(1)
    path = os.path.join(OUT, it["files"][0]["path"])
    sqlite_uri = pathlib.Path(path).as_uri() + "?mode=ro&immutable=1"
    for table in it.get("tables_for_btree_check", []):
        root = next(r[1][3] for r in schema if r[1][0] == "table" and r[1][1] == table)
        rows = sf.rows(root)
        with contextlib.closing(sqlite3.connect(sqlite_uri, uri=True)) as con:
            cols = [c[1] for c in con.execute(f"PRAGMA table_xinfo({table})") if c[6] in (0, 1)]
            ref = con.execute(f"SELECT rowid, {', '.join(cols)} FROM {table} ORDER BY rowid").fetchall()
        mine = []
        for rowid, vals in sorted(rows):
            vals = [rowid if (v is None and k == 0) else v for k, v in enumerate(vals)]  # INTEGER PRIMARY KEY
            mine.append(tuple([rowid] + vals))
        check(mine == ref, f"B-tree walk of {table} disagrees with sqlite3")
        if "payload_sha256" in it:
            check(sha(next(v for r, v in rows if r == 1)[2]) == it["payload_sha256"], "overflow payload")
    with contextlib.closing(sqlite3.connect(sqlite_uri, uri=True)) as con:
        check(con.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "integrity_check")
        for q, expected in it["queries"]:
            got = [list(r) for r in con.execute(q).fetchall()]
            check(got == expected, f"query {q!r}: {got} != {expected}")


# ================================================================ JSONL

def canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def strict_line(line: bytes) -> Any:
    text = line.decode("utf-8")  # raises on invalid UTF-8

    def no_constant(name: str) -> Any:
        raise ValueError(f"non-JSON constant {name}")

    obj = json.loads(text, parse_constant=no_constant)

    def walk(o: Any) -> None:
        if isinstance(o, str):
            o.encode("utf-8")  # raises on lone surrogates
        elif isinstance(o, dict):
            for k, v in o.items():
                walk(k)
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(obj)
    return obj


def verify_jsonl(it: Dict) -> None:
    if "decompresses_to" in it:
        gz, zs = (read(f["path"]) for f in it["files"])
        check(sha(gzip.decompress(gz)) == it["decompressed_sha256"], "gzip content")
        check(sha(zstd_decode(zs)) == it["decompressed_sha256"], "zstd content")
        return
    raw = read(it["files"][0]["path"])
    if not it["valid"]:
        lines = raw.split(b"\n")
        for spec in it["lines"]:
            ok = True
            try:
                strict_line(lines[spec["line"] - 1])
            except (ValueError, UnicodeError):
                ok = False
            check(ok == spec["valid"], f"line {spec['line']}: valid={ok}, expected {spec['valid']}")
        return
    check(raw.startswith(b"\xef\xbb\xbf") == (it["id"] == "j02-bom-crlf-blank"), "BOM presence")
    text = raw.decode("utf-8-sig")
    # split on LF only: U+2028/U+2029 inside strings are not line ends in JSON Lines
    recs = [json.loads(line) for line in text.split("\n") if line.strip()]
    check(len(recs) == it["records"], "record count")
    check([sha(canon(r).encode("utf-8")) for r in recs] == it["record_sha256"], "record content")
    if "records_json" in it:
        check(recs == it["records_json"], "records")


# ================================================================ Hugging Face folder

def verify_hf(it: Dict) -> None:
    base = it["folder"]
    for name, exp in it["contents"].items():
        raw = read(f"{base}/{name}")
        if name.endswith(".json"):
            check(sha(canon(json.loads(raw)).encode("utf-8")) == exp["json_sha256"], f"{name} content")
        else:
            verify_st_one(raw, exp["safetensors"])
    cfg = json.loads(read(f"{base}/config.json"))
    tok = json.loads(read(f"{base}/tokenizer.json"))
    tcfg = json.loads(read(f"{base}/tokenizer_config.json"))
    vocab = tok["model"]["vocab"]
    check(len(vocab) == cfg["vocab_size"], "vocab_size")
    for a, b in tok["model"]["merges"]:
        check(a in vocab and b in vocab and a + b in vocab, f"merge {a} {b} has no token for its parts or result")
    for k, v in tcfg["added_tokens_decoder"].items():
        check(vocab[v["content"]] == int(k), f"added token {k}")
    emb = it["contents"]["model.safetensors"]["safetensors"]["tensors"]
    check(any(t["shape"][0] == cfg["vocab_size"] for t in emb), "embedding rows != vocab_size")


# ================================================================ driver

def main() -> int:
    with open(os.path.join(ROOT, "manifest.json"), encoding="utf-8") as mf:
        manifest = json.load(mf)
    by_id = {it["id"]: it for it in manifest["items"]}
    on_disk = sorted(os.path.relpath(os.path.join(dp, f), OUT).replace(os.sep, "/")
                     for dp, _, fs in os.walk(OUT) for f in fs)
    listed = sorted(f["path"] for it in manifest["items"] for f in it["files"])
    failures = 0
    if on_disk != listed:
        print(f"BAD  files on disk differ from manifest: extra {sorted(set(on_disk) - set(listed))},"
              f" missing {sorted(set(listed) - set(on_disk))}")
        failures += 1
    dispatch: Dict[str, Callable[[Dict], None]] = {
        "gguf": verify_gguf, "safetensors": verify_safetensors, "npy": verify_npy,
        "npz": lambda it: verify_npz(it, by_id), "pytorch-zip": verify_pytorch, "parquet": verify_parquet,
        "sqlite": verify_sqlite, "jsonl": verify_jsonl, "hf-model-folder": verify_hf,
    }
    for it in manifest["items"]:
        try:
            for f in it["files"]:
                raw = read(f["path"])
                check(len(raw) == f["bytes"], f"{f['path']}: size")
                if it["byte_exact"]:
                    check(sha(raw) == f["sha256"], f"{f['path']}: SHA-256")
            dispatch[it["format"]](it)
            print(f"OK   {it['format']:<15} {it['id']}" + ("" if it["valid"] else "  (rejected as expected)"))
        except (Bad, KeyError, ValueError, struct.error, zipfile.BadZipFile, sqlite3.Error) as ex:
            print(f"BAD  {it['format']:<15} {it['id']}: {type(ex).__name__}: {ex}")
            failures += 1
    if len(manifest["items"]) != manifest["item_count"]:
        print("BAD  item_count")
        failures += 1
    if failures:
        print(f"{failures} FAILED")
        return 1
    print("ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
