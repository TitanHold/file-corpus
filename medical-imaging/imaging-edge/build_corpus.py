#!/usr/bin/env python3
"""
build_corpus.py — Build the imaging-edge corpus: synthetic medical images written byte by byte
from the published format specifications, using only the Python standard library (3.12+).

Writers in this file: DICOM PS3.5/PS3.10 (implicit and explicit VR, little and big endian,
deflated, RLE Lossless, JPEG Lossless process 14, encapsulated multi-frame with Basic and
Extended Offset Tables, DICOMDIR per PS3.3 F/PS3.10), NIfTI-1 and NIfTI-2, Analyze 7.5,
MetaImage (.mha/.mhd), NRRD (raw, gzip, ascii, detached) and FreeSurfer MGH/MGZ. Every
compressed byte (deflate, gzip, zlib, RLE, JPEG) comes from encoders in this file, so the
output is byte-identical everywhere.

The pixel content is a handful of "phantoms": small arrays computed from integer formulas
(no patient data, nothing scanned). manifest.json records, for every file, which phantom it
holds, how the stored values map to it, the geometry, and SHA-256 hashes of the canonical
voxel bytes, so a reader under test can be checked without trusting any library.

Usage:  python3 build_corpus.py      (rebuilds formats/ and manifest.json)

Third-party files collected from public projects live in third-party/ and are not touched
here; build_corpus.py only copies their provenance record (third-party/sources.json) into
the manifest.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import struct
import uuid
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "formats")
THIRD = os.path.join(ROOT, "third-party")
NAMESPACE = "https://github.com/adpaolucci/file-corpus/medical-imaging/imaging-edge/"


def uid(name: str) -> str:
    """A valid, stable DICOM UID under the 2.25 (UUID-derived) root (PS3.5 B.2)."""
    return "2.25." + str(uuid.uuid5(uuid.NAMESPACE_URL, NAMESPACE + name).int)


def fmt(x: float) -> str:
    """Shortest clean decimal for headers: 0.45 not 0.45000000000000001, 2 not 2.0."""
    s = "%.10g" % x
    return "0" if s == "-0" else s


# ================================================================ phantoms

class Phantom:
    """dims are (nx, ny, nz[, nt]); values are flattened with x fastest. dtype is one of
    uint8, int16, uint16, float32, rgb8 (three uint8 per voxel, interleaved)."""

    def __init__(self, name: str, dims: Tuple[int, ...], dtype: str, values: List, about: str) -> None:
        self.name, self.dims, self.dtype, self.values, self.about = name, dims, dtype, values, about

    def canonical(self) -> bytes:
        return canonical(self.dtype, self.values)


PACK = {"uint8": "B", "int16": "h", "uint16": "H", "int32": "i", "float32": "f"}


def canonical(dtype: str, values: Sequence) -> bytes:
    """Canonical voxel bytes: little-endian, x fastest; rgb8 interleaved."""
    if dtype == "rgb8":
        return bytes(c for v in values for c in v)
    return struct.pack("<%d%s" % (len(values), PACK[dtype]), *values)


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def ct_hu(i: int, j: int, k: int) -> int:
    x, y = (i - 15.5) / 14.0, (j - 11.5) / 10.0
    r2 = x * x + y * y
    if (i, j) == (3, 4):
        return 3000 + k          # bright marker near the first voxel: shows flips at a glance
    if r2 > 1.0:
        return -1000             # air
    if r2 > 0.7:
        return 1200 + 20 * k     # "bone" ring
    return 40 + 5 * k - 3 * j    # "soft tissue", graded so axes can't be swapped unnoticed


def ct_label(i: int, j: int, k: int) -> int:
    v = ct_hu(i, j, k)
    return 3 if v >= 3000 else 1 if v >= 1200 else 2 if v > -1000 else 0


NX, NY, NZ = 32, 24, 6
CT = Phantom("ct", (NX, NY, NZ), "int16",
             [ct_hu(i, j, k) for k in range(NZ) for j in range(NY) for i in range(NX)],
             "3-D CT-like volume in Hounsfield units: air -1000, a 'bone' ring, graded 'tissue', a 3000+ marker at voxel (3, 4, k)")
LABEL = Phantom("label", (NX, NY, NZ), "uint8",
                [ct_label(i, j, k) for k in range(NZ) for j in range(NY) for i in range(NX)],
                "label map of the ct phantom: 0 air, 1 ring, 2 tissue, 3 marker")
MR_W, MR_H = 40, 30
MR = Phantom("mr", (MR_W, MR_H, 1), "uint16",
             [(i * 97 + j * 61 + ((i * j) % 13) * 37) % 4096 for j in range(MR_H) for i in range(MR_W)],
             "2-D 12-bit MR-like slice (values 0..4095)")
RGB_W, RGB_H = 20, 15
RGB = Phantom("rgb", (RGB_W, RGB_H, 1), "rgb8",
              [((i * 13) % 256, (j * 17) % 256, ((i + j) * 9 + 40) % 256) for j in range(RGB_H) for i in range(RGB_W)],
              "2-D 8-bit RGB image (red follows x, green follows y)")
F4 = (16, 16, 4, 3)
FMRI = Phantom("fmri", F4, "float32",
               [((i - 8) * (j - 8) + 16 * k) / 8 + t * 0.5
                for t in range(F4[3]) for k in range(F4[2]) for j in range(F4[1]) for i in range(F4[0])],
               "4-D float32 time series, 3 volumes; every value is a multiple of 1/8 so float32 holds it exactly")
FLOAT2D = Phantom("float2d", (16, 16, 1), "float32",
                  FMRI.values[16 * 16 * 1:16 * 16 * 2],
                  "slice k=1 of fmri volume 0, as a 2-D float32 image")
SEG_W, SEG_H, SEG_F = 7, 5, 3
SEG = Phantom("seg", (SEG_W, SEG_H, SEG_F), "uint8",
              [1 if (i + 2 * j + 3 * f) % 5 < 2 else 0 for f in range(SEG_F) for j in range(SEG_H) for i in range(SEG_W)],
              "3 binary frames of 7x5 (35 bits each, so frames start mid-byte when packed)")
PHANTOMS = [CT, LABEL, MR, RGB, FMRI, FLOAT2D, SEG]


def slice_of(p: Phantom, k: int) -> List:
    n = p.dims[0] * p.dims[1]
    return p.values[k * n:(k + 1) * n]


# ================================================================ geometry
# The ct/label volume is oblique: the column axis is tilted by atan(3/4) about x, so the
# direction cosines are 0.6/0.8 and the expected affines are exact decimals.

def mat_vec(m, v):
    return [sum(m[r][c] * v[c] for c in range(len(v))) for r in range(len(m))]


class Geometry:
    """LPS (DICOM/ITK/NRRD) frame. dirs[a] is the unit direction of voxel axis a; spacing[a]
    its step in mm; origin the centre of voxel (0,0,0)."""

    def __init__(self, dirs, spacing, origin) -> None:
        self.dirs, self.spacing, self.origin = dirs, spacing, origin

    def lps(self) -> List[List[float]]:
        a = [[self.dirs[c][r] * self.spacing[c] for c in range(3)] + [self.origin[r]] for r in range(3)]
        return a + [[0.0, 0.0, 0.0, 1.0]]

    def ras(self) -> List[List[float]]:
        m = self.lps()
        return [[-x for x in m[0]], [-x for x in m[1]], m[2][:], m[3][:]]

    def position(self, k: int) -> List[float]:
        return [self.origin[r] + k * self.spacing[2] * self.dirs[2][r] for r in range(3)]


def clean(m):
    return [[round(x, 10) + 0.0 for x in row] for row in m]


CT_GEOM = Geometry([(1.0, 0.0, 0.0), (0.0, 0.8, -0.6), (0.0, 0.6, 0.8)], (0.5, 0.75, 2.5), (-8.0, -12.5, 40.0))
FMRI_GEOM = Geometry([(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)], (1.5, 1.5, 3.0), (10.0, -20.0, 5.0))
FLAT_GEOM = Geometry([(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)], (0.25, 0.25, 1.0), (0.0, 0.0, 0.0))
GEOM = {"ct": CT_GEOM, "label": CT_GEOM, "fmri": FMRI_GEOM, "rgb": FLAT_GEOM, "mr": FLAT_GEOM,
        "float2d": FLAT_GEOM}


def quatern(R) -> Tuple[float, float, float, float]:
    """nifti_mat44_to_quatern for a pure rotation (columns = axis directions in RAS)."""
    R = [row[:] for row in R]
    det = (R[0][0] * (R[1][1] * R[2][2] - R[1][2] * R[2][1]) - R[0][1] * (R[1][0] * R[2][2] - R[1][2] * R[2][0])
           + R[0][2] * (R[1][0] * R[2][1] - R[1][1] * R[2][0]))
    qfac = 1.0
    if det < 0:
        qfac = -1.0
        for r in range(3):
            R[r][2] = -R[r][2]
    a = R[0][0] + R[1][1] + R[2][2] + 1.0
    if a > 0.5:
        a = 0.5 * math.sqrt(a)
        b, c, d = 0.25 * (R[2][1] - R[1][2]) / a, 0.25 * (R[0][2] - R[2][0]) / a, 0.25 * (R[1][0] - R[0][1]) / a
    else:
        xd, yd, zd = 1 + R[0][0] - (R[1][1] + R[2][2]), 1 + R[1][1] - (R[0][0] + R[2][2]), 1 + R[2][2] - (R[0][0] + R[1][1])
        if xd > 1.0:
            b = 0.5 * math.sqrt(xd); c = 0.25 * (R[0][1] + R[1][0]) / b; d = 0.25 * (R[0][2] + R[2][0]) / b; a = 0.25 * (R[2][1] - R[1][2]) / b
        elif yd > 1.0:
            c = 0.5 * math.sqrt(yd); b = 0.25 * (R[0][1] + R[1][0]) / c; d = 0.25 * (R[1][2] + R[2][1]) / c; a = 0.25 * (R[0][2] - R[2][0]) / c
        else:
            d = 0.5 * math.sqrt(zd); b = 0.25 * (R[0][2] + R[2][0]) / d; c = 0.25 * (R[1][2] + R[2][1]) / d; a = 0.25 * (R[1][0] - R[0][1]) / d
        if a < 0.0:
            b, c, d = -b, -c, -d
    return b, c, d, qfac


def ras_rotation(g: Geometry):
    flip = (-1.0, -1.0, 1.0)
    return [[flip[r] * g.dirs[c][r] for c in range(3)] for r in range(3)]


# ================================================================ deflate (RFC 1951)
# Same encoder as archives/archive-edge: one fixed-Huffman block with greedy LZ77 matches.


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



def gzip_bytes(data: bytes, name: Optional[str] = None) -> bytes:
    """RFC 1952 member: MTIME 0, XFL 0, OS 255 (unknown), optional FNAME."""
    flags = 0x08 if name else 0
    head = b"\x1f\x8b\x08" + bytes([flags]) + b"\0\0\0\0" + b"\0\xff"
    if name:
        head += name.encode("latin-1") + b"\0"
    crc = 0
    import zlib as _z  # crc32 only; zlib's checksum is the same on every build
    crc = _z.crc32(data)
    return head + deflate(data) + struct.pack("<II", crc, len(data) & 0xFFFFFFFF)


def adler32(data: bytes) -> int:
    a, b = 1, 0
    for i in range(0, len(data), 5552):
        for x in data[i:i + 5552]:
            a += x
            b += a
        a %= 65521
        b %= 65521
    return (b << 16) | a


def zlib_bytes(data: bytes) -> bytes:
    """RFC 1950 wrapper: CMF 0x78, FLG 0x01 (fastest, FCHECK valid), deflate, Adler-32."""
    return b"\x78\x01" + deflate(data) + struct.pack(">I", adler32(data))


# ================================================================ DICOM RLE Lossless (PS3.5 G)

def packbits(row: bytes) -> bytes:
    out, i, n = bytearray(), 0, len(row)
    while i < n:
        run = 1
        while i + run < n and run < 128 and row[i + run] == row[i]:
            run += 1
        if run >= 2:
            out += bytes([257 - run, row[i]])
            i += run
            continue
        j = i + 1
        while j < n and j - i < 128 and not (j + 1 < n and row[j] == row[j + 1]):
            j += 1
        out += bytes([j - i - 1]) + row[i:j]
        i = j
    return bytes(out)


def rle_frame(planes: List[bytes], width: int) -> bytes:
    """One RLE frame: 64-byte header (segment count + 15 offsets), then one segment per byte
    plane (most significant byte first), each row encoded on its own, segments padded even."""
    segs = []
    for p in planes:
        s = b"".join(packbits(p[r:r + width]) for r in range(0, len(p), width))
        segs.append(s + (b"\0" if len(s) % 2 else b""))
    offsets, pos = [], 64
    for s in segs:
        offsets.append(pos)
        pos += len(s)
    header = struct.pack("<16I", len(segs), *(offsets + [0] * (15 - len(offsets))))
    return header + b"".join(segs)


def rle_planes_u16(values: Sequence[int]) -> List[bytes]:
    return [bytes((v >> 8) & 0xFF for v in values), bytes(v & 0xFF for v in values)]


def rle_planes_rgb(values: Sequence[Tuple[int, int, int]]) -> List[bytes]:
    return [bytes(v[c] for v in values) for c in range(3)]


# ================================================================ JPEG Lossless, process 14 (ITU T.81 H)

def huffman_lengths(freq: List[int]) -> List[int]:
    """Code lengths per symbol, limited to 16 bits, following T.81 K.2 (with the reserved
    all-ones code point)."""
    freq = freq[:] + [1]                  # symbol len(freq) reserves the all-ones code
    n = len(freq)
    size, others = [0] * n, [-1] * n
    live = [f > 0 for f in freq]
    f = freq[:]
    while True:
        cand = [i for i in range(n) if live[i] and f[i] > 0]
        if len(cand) < 2:
            break
        v1 = min(cand, key=lambda i: (f[i], -i))
        cand.remove(v1)
        v2 = min(cand, key=lambda i: (f[i], -i))
        f[v1] += f[v2]
        f[v2] = 0
        live[v2] = False
        for v in (v1, v2):
            node = v
            while True:
                size[node] += 1
                if others[node] == -1:
                    break
                node = others[node]
            if v == v1:
                others[node] = v2
    bits = [0] * 33
    for s in size:
        if s:
            bits[s] += 1
    i = 32
    while i > 16:
        while bits[i] > 0:
            j = i - 2
            while bits[j] == 0:
                j -= 1
            bits[i] -= 2
            bits[i - 1] += 1
            bits[j + 1] += 2
            bits[j] -= 1
        i -= 1
    while bits[i] == 0:
        i -= 1
    bits[i] -= 1                          # remove the reserved code
    order = sorted((s, sym) for sym, s in enumerate(size[:-1]) if s)
    lengths, k = [0] * (n - 1), 0
    for length in range(1, 17):
        for _ in range(bits[length]):
            lengths[order[k][1]] = length
            k += 1
    return lengths


def canonical_codes(lengths: List[int]) -> Dict[int, Tuple[int, int]]:
    codes, code = {}, 0
    for length in range(1, 17):
        for sym in range(len(lengths)):
            if lengths[sym] == length:
                codes[sym] = (code, length)
                code += 1
        code <<= 1
    return codes


def ssss(diff: int) -> int:
    return 0 if diff == 0 else abs(diff).bit_length()


def jpeg_lossless(values: Sequence[int], width: int, height: int, precision: int, predictor: int) -> bytes:
    """Single-component, single-scan lossless JPEG (SOF3), point transform 0."""
    mask = (1 << 16) - 1
    diffs = []
    for y in range(height):
        for x in range(width):
            v = values[y * width + x]
            if x == 0 and y == 0:
                px = 1 << (precision - 1)
            elif y == 0:
                px = values[x - 1]
            elif x == 0:
                px = values[(y - 1) * width]
            else:
                ra, rb, rc = values[y * width + x - 1], values[(y - 1) * width + x], values[(y - 1) * width + x - 1]
                px = {1: ra, 2: rb, 3: rc, 4: ra + rb - rc, 5: ra + ((rb - rc) >> 1),
                      6: rb + ((ra - rc) >> 1), 7: (ra + rb) >> 1}[predictor]
            d = (v - px) & mask
            if d >= 32768:
                d -= 65536
            diffs.append(d)
    freq = [0] * 17
    for d in diffs:
        freq[ssss(d)] += 1
    lengths = huffman_lengths(freq)
    codes = canonical_codes(lengths)
    out = bytearray(b"\xff\xd8")
    out += b"\xff\xc3" + struct.pack(">HBHHB", 11, precision, height, width, 1) + bytes([1, 0x11, 0])
    counts = [sum(1 for s in lengths if s == length) for length in range(1, 17)]
    syms = [sym for length in range(1, 17) for sym in range(17) if lengths[sym] == length]
    out += b"\xff\xc4" + struct.pack(">HB", 2 + 1 + 16 + len(syms), 0x00) + bytes(counts) + bytes(syms)
    out += b"\xff\xda" + struct.pack(">HB", 8, 1) + bytes([1, 0x00, predictor, 0, 0])
    acc, nbits, ecs = 0, 0, bytearray()

    def put(value: int, n: int) -> None:
        nonlocal acc, nbits
        acc = (acc << n) | (value & ((1 << n) - 1))
        nbits += n
        while nbits >= 8:
            byte = (acc >> (nbits - 8)) & 0xFF
            ecs.append(byte)
            if byte == 0xFF:
                ecs.append(0)
            nbits -= 8
        acc &= (1 << nbits) - 1

    for d in diffs:
        s = ssss(d)
        put(*codes[s])
        if 0 < s < 16:
            put(d if d >= 0 else d - 1, s)
    if nbits:
        put((1 << (8 - nbits)) - 1, 8 - nbits)
    return bytes(out + ecs + b"\xff\xd9")


# ================================================================ DICOM data sets (PS3.5)

DICT = {
    "FileMetaInformationGroupLength": (0x00020000, "UL"), "FileMetaInformationVersion": (0x00020001, "OB"),
    "MediaStorageSOPClassUID": (0x00020002, "UI"), "MediaStorageSOPInstanceUID": (0x00020003, "UI"),
    "TransferSyntaxUID": (0x00020010, "UI"), "ImplementationClassUID": (0x00020012, "UI"),
    "ImplementationVersionName": (0x00020013, "SH"),
    "FileSetID": (0x00041130, "CS"),
    "OffsetOfTheFirstDirectoryRecordOfTheRootDirectoryEntity": (0x00041200, "UL"),
    "OffsetOfTheLastDirectoryRecordOfTheRootDirectoryEntity": (0x00041202, "UL"),
    "FileSetConsistencyFlag": (0x00041212, "US"), "DirectoryRecordSequence": (0x00041220, "SQ"),
    "OffsetOfTheNextDirectoryRecord": (0x00041400, "UL"), "RecordInUseFlag": (0x00041410, "US"),
    "OffsetOfReferencedLowerLevelDirectoryEntity": (0x00041420, "UL"), "DirectoryRecordType": (0x00041430, "CS"),
    "ReferencedFileID": (0x00041500, "CS"), "ReferencedSOPClassUIDInFile": (0x00041510, "UI"),
    "ReferencedSOPInstanceUIDInFile": (0x00041511, "UI"), "ReferencedTransferSyntaxUIDInFile": (0x00041512, "UI"),
    "SpecificCharacterSet": (0x00080005, "CS"), "ImageType": (0x00080008, "CS"),
    "SOPClassUID": (0x00080016, "UI"), "SOPInstanceUID": (0x00080018, "UI"),
    "StudyDate": (0x00080020, "DA"), "ContentDate": (0x00080023, "DA"), "AcquisitionDateTime": (0x0008002A, "DT"),
    "StudyTime": (0x00080030, "TM"), "ContentTime": (0x00080033, "TM"), "AccessionNumber": (0x00080050, "SH"),
    "Modality": (0x00080060, "CS"), "Manufacturer": (0x00080070, "LO"), "InstitutionName": (0x00080080, "LO"),
    "ReferringPhysicianName": (0x00080090, "PN"), "LongCodeValue": (0x00080119, "UC"),
    "RetrieveURL": (0x00081190, "UR"), "StudyDescription": (0x00081030, "LO"),
    "SeriesDescription": (0x0008103E, "LO"), "ReferencedImageSequence": (0x00081140, "SQ"),
    "ReferencedSOPClassUID": (0x00081150, "UI"), "ReferencedSOPInstanceUID": (0x00081155, "UI"),
    "ReferencedFrameNumber": (0x00081160, "IS"),
    "PatientName": (0x00100010, "PN"), "PatientID": (0x00100020, "LO"), "PatientBirthDate": (0x00100030, "DA"),
    "PatientSex": (0x00100040, "CS"), "PatientAge": (0x00101010, "AS"), "PatientWeight": (0x00101030, "DS"),
    "PatientIdentityRemoved": (0x00120062, "CS"), "DeidentificationMethod": (0x00120063, "LO"),
    "SliceThickness": (0x00180050, "DS"), "KVP": (0x00180060, "DS"),
    "StudyInstanceUID": (0x0020000D, "UI"), "SeriesInstanceUID": (0x0020000E, "UI"), "StudyID": (0x00200010, "SH"),
    "SeriesNumber": (0x00200011, "IS"), "InstanceNumber": (0x00200013, "IS"),
    "ImagePositionPatient": (0x00200032, "DS"), "ImageOrientationPatient": (0x00200037, "DS"),
    "FrameOfReferenceUID": (0x00200052, "UI"), "PositionReferenceIndicator": (0x00201040, "LO"),
    "ImageComments": (0x00204000, "LT"),
    "FrameContentSequence": (0x00209111, "SQ"), "PlanePositionSequence": (0x00209113, "SQ"),
    "PlaneOrientationSequence": (0x00209116, "SQ"), "DimensionIndexValues": (0x00209157, "UL"),
    "InStackPositionNumber": (0x00209057, "UL"), "StackID": (0x00209056, "SH"),
    "SamplesPerPixel": (0x00280002, "US"), "PhotometricInterpretation": (0x00280004, "CS"),
    "PlanarConfiguration": (0x00280006, "US"), "NumberOfFrames": (0x00280008, "IS"),
    "FrameIncrementPointer": (0x00280009, "AT"), "Rows": (0x00280010, "US"), "Columns": (0x00280011, "US"),
    "PixelSpacing": (0x00280030, "DS"), "BitsAllocated": (0x00280100, "US"), "BitsStored": (0x00280101, "US"),
    "HighBit": (0x00280102, "US"), "PixelRepresentation": (0x00280103, "US"),
    "BurnedInAnnotation": (0x00280301, "CS"),
    "WindowCenter": (0x00281050, "DS"), "WindowWidth": (0x00281051, "DS"), "RescaleIntercept": (0x00281052, "DS"),
    "RescaleSlope": (0x00281053, "DS"), "RescaleType": (0x00281054, "LO"),
    "RedPaletteColorLookupTableDescriptor": (0x00281101, "US"),
    "GreenPaletteColorLookupTableDescriptor": (0x00281102, "US"),
    "BluePaletteColorLookupTableDescriptor": (0x00281103, "US"),
    "RedPaletteColorLookupTableData": (0x00281201, "OW"), "GreenPaletteColorLookupTableData": (0x00281202, "OW"),
    "BluePaletteColorLookupTableData": (0x00281203, "OW"), "LossyImageCompression": (0x00282110, "CS"),
    "PixelMeasuresSequence": (0x00289110, "SQ"), "PixelValueTransformationSequence": (0x00289145, "SQ"),
    "SegmentationType": (0x00620001, "CS"), "SegmentSequence": (0x00620002, "SQ"),
    "SegmentNumber": (0x00620004, "US"), "SegmentLabel": (0x00620005, "LO"),
    "SegmentAlgorithmType": (0x00620008, "CS"), "SegmentIdentificationSequence": (0x0062000A, "SQ"),
    "ReferencedSegmentNumber": (0x0062000B, "US"),
    "ContentLabel": (0x00700080, "CS"), "ContentDescription": (0x00700081, "LO"),
    "ContentCreatorName": (0x00700084, "PN"),
    "SharedFunctionalGroupsSequence": (0x52009229, "SQ"), "PerFrameFunctionalGroupsSequence": (0x52009230, "SQ"),
    "OverlayRows": (0x60000010, "US"), "OverlayColumns": (0x60000011, "US"),
    "OverlayDescription": (0x60000022, "LO"), "OverlayType": (0x60000040, "CS"), "OverlayOrigin": (0x60000050, "SS"),
    "OverlayBitsAllocated": (0x60000100, "US"), "OverlayBitPosition": (0x60000102, "US"),
    "OverlayData": (0x60003000, "OW"),
    "ExtendedOffsetTable": (0x7FE00001, "OV"), "ExtendedOffsetTableLengths": (0x7FE00002, "OV"),
    "FloatPixelData": (0x7FE00008, "OF"), "PixelData": (0x7FE00010, "OW"),
}
LONG_VR = {"OB", "OD", "OF", "OL", "OV", "OW", "SQ", "SV", "UC", "UR", "UT", "UN", "UV"}
TEXT_VR = {"SH", "LO", "ST", "LT", "UT", "UC", "PN"}         # affected by Specific Character Set
NUM_FMT = {"US": "H", "SS": "h", "UL": "I", "SL": "i", "FL": "f", "FD": "d", "UV": "Q", "SV": "q",
           "OF": "f", "OD": "d", "OL": "I", "OV": "Q"}

TS_IMPLICIT = "1.2.840.10008.1.2"
TS_EXPLICIT_LE = "1.2.840.10008.1.2.1"
TS_DEFLATED = "1.2.840.10008.1.2.1.99"
TS_EXPLICIT_BE = "1.2.840.10008.1.2.2"
TS_JPEG_LL14 = "1.2.840.10008.1.2.4.57"
TS_JPEG_LL14_SV1 = "1.2.840.10008.1.2.4.70"
TS_RLE = "1.2.840.10008.1.2.5"
TS_NAMES = {TS_IMPLICIT: "Implicit VR Little Endian", TS_EXPLICIT_LE: "Explicit VR Little Endian",
            TS_DEFLATED: "Deflated Explicit VR Little Endian", TS_EXPLICIT_BE: "Explicit VR Big Endian (retired)",
            TS_JPEG_LL14: "JPEG Lossless, Non-Hierarchical (Process 14)",
            TS_JPEG_LL14_SV1: "JPEG Lossless, Non-Hierarchical, First-Order Prediction (Process 14, SV1)",
            TS_RLE: "RLE Lossless"}

SOP_CT = "1.2.840.10008.5.1.4.1.1.2"
SOP_ENHANCED_CT = "1.2.840.10008.5.1.4.1.1.2.1"
SOP_MR = "1.2.840.10008.5.1.4.1.1.4"
SOP_SC = "1.2.840.10008.5.1.4.1.1.7"
SOP_SC_MULTIFRAME_WORD = "1.2.840.10008.5.1.4.1.1.7.3"
SOP_SEG = "1.2.840.10008.5.1.4.1.1.66.4"
SOP_PMAP = "1.2.840.10008.5.1.4.1.1.30"
SOP_DICOMDIR = "1.2.840.10008.1.3.10"
IMPLEMENTATION_UID = uid("implementation")
IMPLEMENTATION_NAME = "FILECORPUS_1"


class Seq:
    """Sequence value. undefined: write the SQ with undefined length and a delimiter;
    item_undefined: likewise for every item."""

    def __init__(self, items: List[List], undefined: bool = False, item_undefined: bool = False) -> None:
        self.items, self.undefined, self.item_undefined = items, undefined, item_undefined


class Encap:
    """Encapsulated pixel data: a Basic Offset Table item, then fragments (PS3.5 A.4)."""

    def __init__(self, fragments: List[bytes], bot: Optional[List[int]] = None) -> None:
        self.fragments, self.bot = fragments, bot or []


def E(key, value, vr: Optional[str] = None):
    """Element: key is a DICT name or a (group, element) tuple; vr overrides the dictionary."""
    if isinstance(key, tuple):
        tag = (key[0] << 16) | key[1]
        return (tag, vr, value)
    tag, dvr = DICT[key]
    return (tag, vr or dvr, value)


def enc_text(vr: str, value, codec) -> bytes:
    if isinstance(value, (list, tuple)):
        parts = [enc_text(vr, v, codec) for v in value]
        return b"\\".join(parts)
    if vr in TEXT_VR:
        return codec(vr, str(value))
    return str(value).encode("ascii")


def enc_value(vr: str, value, little: bool, codec) -> bytes:
    e = "<" if little else ">"
    if isinstance(value, bytes):
        b = value
    elif vr in NUM_FMT:
        vals = value if isinstance(value, (list, tuple)) else [value]
        b = struct.pack(e + "%d%s" % (len(vals), NUM_FMT[vr]), *vals)
    elif vr == "AT":
        vals = value if isinstance(value, list) else [value]
        b = b"".join(struct.pack(e + "HH", t >> 16, t & 0xFFFF) for t in vals)
    elif vr == "OW":
        b = struct.pack(e + "%dH" % len(value), *value)
    else:
        b = enc_text(vr, value, codec)
    if len(b) % 2:
        b += b"\0" if vr in ("UI", "OB", "UN") else b" "
    return b


def ascii_codec(vr: str, s: str) -> bytes:
    return s.encode("ascii")


def enc_tag(tag: int, little: bool) -> bytes:
    return struct.pack("<HH" if little else ">HH", tag >> 16, tag & 0xFFFF)


def enc_header(tag: int, vr: Optional[str], length: int, explicit: bool, little: bool) -> bytes:
    e = "<" if little else ">"
    if not explicit or tag >> 16 == 0xFFFE:
        return enc_tag(tag, little) + struct.pack(e + "I", length)
    if vr in LONG_VR:
        return enc_tag(tag, little) + vr.encode() + b"\0\0" + struct.pack(e + "I", length)
    return enc_tag(tag, little) + vr.encode() + struct.pack(e + "H", length)


UNDEFINED = 0xFFFFFFFF


def enc_dataset(elems: List, explicit: bool = True, little: bool = True, codec=ascii_codec, keep_order: bool = False) -> bytes:
    out = bytearray()
    items = elems if keep_order else sorted(elems, key=lambda el: el[0])
    for tag, vr, value in items:
        if isinstance(value, Seq):
            body = bytearray()
            for item in value.items:
                ib = enc_dataset(item, explicit, little, codec)
                if value.item_undefined:
                    body += enc_header(0xFFFEE000, None, UNDEFINED, explicit, little) + ib
                    body += enc_header(0xFFFEE00D, None, 0, explicit, little)
                else:
                    body += enc_header(0xFFFEE000, None, len(ib), explicit, little) + ib
            if value.undefined:
                out += enc_header(tag, vr, UNDEFINED, explicit, little) + body
                out += enc_header(0xFFFEE0DD, None, 0, explicit, little)
            else:
                out += enc_header(tag, vr, len(body), explicit, little) + body
        elif isinstance(value, Encap):
            body = bytearray(enc_header(0xFFFEE000, None, 4 * len(value.bot), explicit, little))
            body += struct.pack("<%dI" % len(value.bot), *value.bot)
            for frag in value.fragments:
                assert len(frag) % 2 == 0, "fragments are even length"
                body += enc_header(0xFFFEE000, None, len(frag), explicit, little) + frag
            out += enc_header(tag, "OB", UNDEFINED, explicit, little) + body
            out += enc_header(0xFFFEE0DD, None, 0, explicit, little)
        elif isinstance(value, tuple) and value and value[0] == "UNDEFINED-UN":
            # an explicit VR UN element of undefined length holding implicit VR LE items (PS3.5 6.2.2)
            body = value[1]
            out += enc_header(tag, "UN", UNDEFINED, explicit, little) + body
            out += enc_header(0xFFFEE0DD, None, 0, explicit, little)
        else:
            b = enc_value(vr, value, little, codec)
            out += enc_header(tag, vr, len(b), explicit, little) + b
    return bytes(out)


def file_meta(sop_class: str, sop_instance: str, ts: str, group_length: bool = True) -> bytes:
    elems = [
        E("FileMetaInformationVersion", b"\x00\x01"),
        E("MediaStorageSOPClassUID", sop_class),
        E("MediaStorageSOPInstanceUID", sop_instance),
        E("TransferSyntaxUID", ts),
        E("ImplementationClassUID", IMPLEMENTATION_UID),
        E("ImplementationVersionName", IMPLEMENTATION_NAME),
    ]
    body = enc_dataset(elems)
    if not group_length:
        return body
    return enc_dataset([E("FileMetaInformationGroupLength", len(body))]) + body


def dicom_file(ds: List, ts: str, *, codec=ascii_codec, preamble: bool = True, meta: bool = True,
               meta_group_length: bool = True) -> bytes:
    sop_class = next(v for t, _, v in ds if t == DICT["SOPClassUID"][0])
    sop_inst = next(v for t, _, v in ds if t == DICT["SOPInstanceUID"][0])
    explicit = ts != TS_IMPLICIT
    little = ts != TS_EXPLICIT_BE
    body = enc_dataset(ds, explicit, little, codec)
    if ts == TS_DEFLATED:
        body = deflate(body)
        if len(body) % 2:
            body += b"\0"
    head = (b"\0" * 128 + b"DICM") if preamble else b""
    if meta:
        head += file_meta(sop_class, sop_inst, ts, meta_group_length)
    return head + body


# ---------------------------------------------------------------- common modules

STUDY_UID = uid("study-1")
FOR_UID = uid("frame-of-reference-ct")
FICTIONAL = "fictional phantom, no patient: values computed from formulas in build_corpus.py"


def patient_study(name: str = "Corpus^Phantom", pid: str = "FC-0001", charset: Optional[str] = None,
                  study_desc: str = "Corpus phantom study") -> List:
    ds = [
        E("PatientName", name), E("PatientID", pid), E("PatientBirthDate", ""), E("PatientSex", "O"),
        E("PatientIdentityRemoved", "YES"), E("DeidentificationMethod", "synthetic phantom; never contained patient data"),
        E("StudyInstanceUID", STUDY_UID), E("StudyDate", "20260101"), E("StudyTime", "090000"),
        E("ReferringPhysicianName", ""), E("StudyID", "1"), E("AccessionNumber", ""),
        E("StudyDescription", study_desc), E("Manufacturer", "file-corpus"),
        E("InstitutionName", "Example Imaging Lab"),
    ]
    if charset:
        ds.append(E("SpecificCharacterSet", charset))
    return ds


def series(key: str, modality: str, number: int, desc: str) -> List:
    return [E("SeriesInstanceUID", uid("series-" + key)), E("Modality", modality),
            E("SeriesNumber", str(number)), E("SeriesDescription", desc)]


def instance(key: str, sop_class: str, number: int = 1) -> List:
    return [E("SOPClassUID", sop_class), E("SOPInstanceUID", uid("instance-" + key)),
            E("InstanceNumber", str(number)), E("ContentDate", "20260101"), E("ContentTime", "090000")]


def plane(g: Geometry, k: int) -> List:
    iop = [fmt(x) for x in g.dirs[0]] + [fmt(x) for x in g.dirs[1]]
    return [E("ImagePositionPatient", [fmt(x) for x in g.position(k)]), E("ImageOrientationPatient", iop),
            E("PixelSpacing", [fmt(g.spacing[1]), fmt(g.spacing[0])]), E("SliceThickness", fmt(g.spacing[2])),
            E("FrameOfReferenceUID", FOR_UID), E("PositionReferenceIndicator", "")]


def pixel_module(rows: int, cols: int, *, samples: int = 1, photometric: str = "MONOCHROME2", bits: int = 16,
                 stored: Optional[int] = None, signed: int = 0, planar: Optional[int] = None,
                 frames: Optional[int] = None) -> List:
    stored = stored or bits
    ds = [E("SamplesPerPixel", samples), E("PhotometricInterpretation", photometric), E("Rows", rows),
          E("Columns", cols), E("BitsAllocated", bits), E("BitsStored", stored), E("HighBit", stored - 1),
          E("PixelRepresentation", signed)]
    if planar is not None:
        ds.append(E("PlanarConfiguration", planar))
    if frames is not None:
        ds.append(E("NumberOfFrames", str(frames)))
    return ds


def words(values: Sequence[int]) -> List[int]:
    return [v & 0xFFFF for v in values]


def native_bytes(values: Sequence[int], bits: int, little: bool) -> bytes:
    if bits == 8:
        b = bytes(values)
    elif bits == 16:
        b = struct.pack(("<" if little else ">") + "%dH" % len(values), *words(values))
    else:
        raise ValueError(bits)
    return b + (b"\0" if len(b) % 2 else b"")


def pack_bits(bits_: Sequence[int]) -> bytes:
    """1-bit pixels, first pixel in the least significant bit (PS3.5 D.2)."""
    out = bytearray((len(bits_) + 7) // 8)
    for n, v in enumerate(bits_):
        if v:
            out[n // 8] |= 1 << (n % 8)
    return bytes(out) + (b"\0" if len(out) % 2 else b"")


# ---------------------------------------------------------------- the DICOM cases

def stored_entry(canon: str, values: Sequence, rows: int, cols: int, frames: int = 1,
                 sample_points: Sequence[Tuple[int, int, int]] = ((0, 0, 0),)) -> Dict:
    """Ground truth for the decoded stored pixel values (frames in file order)."""
    if canon == "bit":
        b = bytes(values)
    elif canon in ("rgb8", "ybr8"):
        b = bytes(c for v in values for c in v)
    else:
        b = canonical(canon, values)
    per = rows * cols
    pts = []
    for f, r, c in sample_points:
        v = values[f * per + r * cols + c]
        pts.append([f, r, c, list(v) if isinstance(v, tuple) else v])
    return {"canonical": canon, "count": len(values), "sha256": sha(b), "samples": pts}


def ds_attr(ds: List, *keys: str) -> Dict:
    """Expected values of selected attributes as a reader should report them: text with
    padding removed, multi-valued text as a list, numbers as a list."""
    out = {}
    for key in keys:
        tag = DICT[key][0]
        el = next(e for e in ds if e[0] == tag)
        out[key] = el[2]
    return out


DICOM_CASES: List[Dict] = []
DICOM_FILES: Dict[str, bytes] = {}


def add_case(rel: str, data: bytes, entry: Dict) -> None:
    DICOM_FILES[rel] = data
    entry["file"] = rel
    entry["bytes"] = len(data)
    entry["sha256"] = sha(data)
    DICOM_CASES.append(entry)


def base_entry(cid: str, covers: List[str], ts: str, sop: str, **kw) -> Dict:
    e = {"id": cid, "covers": covers, "synthetic": True, "transfer_syntax": ts,
         "transfer_syntax_name": TS_NAMES[ts], "sop_class": sop, "preamble": True, "file_meta": True}
    e.update(kw)
    return e


CT_STORED = [[v + 1024 for v in slice_of(CT, k)] for k in range(NZ)]     # unsigned 12-bit
CT_PIX = dict(bits=16, stored=12, signed=0)
CT_RESCALE = [E("RescaleIntercept", "-1024"), E("RescaleSlope", "1"), E("RescaleType", "HU"),
              E("WindowCenter", "40"), E("WindowWidth", "400")]


def ct_series() -> Dict:
    """Six single-frame CT files and a DICOMDIR. File IM000001 holds the highest slice:
    InstanceNumber runs against the spatial order, so readers must sort by position."""
    files, refs = [], []
    for n in range(1, NZ + 1):
        k = NZ - n
        key = "ct-series-%d" % n
        ds = (patient_study() + series("ct", "CT", 1, "Oblique CT phantom, one file per slice")
              + instance(key, SOP_CT, n) + plane(CT_GEOM, k) + pixel_module(NY, NX, **CT_PIX) + CT_RESCALE
              + [E("ImageType", ["ORIGINAL", "PRIMARY", "AXIAL"]), E("KVP", "120"),
                 E("PixelData", native_bytes(CT_STORED[k], 16, True))])
        rel = "dicom/ct-series/IM%06d" % n
        DICOM_FILES[rel] = dicom_file(ds, TS_EXPLICIT_LE)
        files.append({"file": rel, "instance_number": n, "slice_index": k, "sop_instance": uid("instance-" + key),
                      "image_position": [float(fmt(x)) for x in CT_GEOM.position(k)],
                      "bytes": len(DICOM_FILES[rel]), "sha256": sha(DICOM_FILES[rel]),
                      "pixel": stored_entry("uint16", CT_STORED[k], NY, NX, 1, ((0, 4, 3), (0, 0, 0), (0, 12, 16)))})
        refs.append((n, key, rel))
    dicomdir = build_dicomdir(refs)
    DICOM_FILES["dicom/ct-series/DICOMDIR"] = dicomdir
    return {
        "id": "s01-ct-series",
        "covers": ["a series as one file per slice, Explicit VR Little Endian",
                   "oblique ImageOrientationPatient (direction cosines 0.8/0.6)",
                   "PixelSpacing row/column spacings differ (0.75 vs 0.5 mm), so swapping them shows",
                   "InstanceNumber runs opposite to the slice position",
                   "12 bits stored in 16, RescaleIntercept -1024 to Hounsfield units",
                   "DICOMDIR (PS3.10 media directory) with PATIENT/STUDY/SERIES/IMAGE records and byte offsets",
                   "file names without extension, as DICOM media require"],
        "synthetic": True, "transfer_syntax": TS_EXPLICIT_LE, "transfer_syntax_name": TS_NAMES[TS_EXPLICIT_LE],
        "sop_class": SOP_CT, "files": files,
        "dicomdir": {"file": "dicom/ct-series/DICOMDIR", "bytes": len(dicomdir), "sha256": sha(dicomdir),
                     "records": ["PATIENT", "STUDY", "SERIES"] + ["IMAGE"] * NZ,
                     "file_set_id": "IMAGINGEDGE"},
        "volume": {"phantom": "ct", "sort": "by ImagePositionPatient along the slice normal",
                   "rescale": {"slope": 1, "intercept": -1024},
                   "hu_sha256": sha(CT.canonical()), "affine_lps": clean(CT_GEOM.lps()),
                   "image_orientation": [float(fmt(x)) for x in CT_GEOM.dirs[0] + CT_GEOM.dirs[1]],
                   "pixel_spacing": [CT_GEOM.spacing[1], CT_GEOM.spacing[0]]},
    }


def build_dicomdir(refs: List[Tuple[int, str, str]]) -> bytes:
    """Records in one sequence; offsets point at each record's item tag, counted from the first
    byte of the file. Lay out once with zero offsets, measure, then fill them in (UL values have
    fixed size, so positions don't move)."""

    def records(offsets: Dict[str, int]) -> List[List]:
        def o(name: str) -> int:
            return offsets.get(name, 0)

        recs = [
            [E("OffsetOfTheNextDirectoryRecord", 0), E("RecordInUseFlag", 0xFFFF),
             E("OffsetOfReferencedLowerLevelDirectoryEntity", o("study")), E("DirectoryRecordType", "PATIENT"),
             E("SpecificCharacterSet", "ISO_IR 100"), E("PatientName", "Corpus^Phantom"), E("PatientID", "FC-0001")],
            [E("OffsetOfTheNextDirectoryRecord", 0), E("RecordInUseFlag", 0xFFFF),
             E("OffsetOfReferencedLowerLevelDirectoryEntity", o("series")), E("DirectoryRecordType", "STUDY"),
             E("SpecificCharacterSet", "ISO_IR 100"), E("StudyDate", "20260101"), E("StudyTime", "090000"),
             E("StudyDescription", "Corpus phantom study"), E("StudyInstanceUID", STUDY_UID), E("StudyID", "1"),
             E("AccessionNumber", "")],
            [E("OffsetOfTheNextDirectoryRecord", 0), E("RecordInUseFlag", 0xFFFF),
             E("OffsetOfReferencedLowerLevelDirectoryEntity", o("image1")), E("DirectoryRecordType", "SERIES"),
             E("SpecificCharacterSet", "ISO_IR 100"), E("Modality", "CT"),
             E("SeriesInstanceUID", uid("series-ct")), E("SeriesNumber", "1")],
        ]
        for idx, (n, key, rel) in enumerate(refs):
            nxt = o("image%d" % (idx + 2)) if idx + 1 < len(refs) else 0
            recs.append([E("OffsetOfTheNextDirectoryRecord", nxt), E("RecordInUseFlag", 0xFFFF),
                         E("OffsetOfReferencedLowerLevelDirectoryEntity", 0), E("DirectoryRecordType", "IMAGE"),
                         E("SpecificCharacterSet", "ISO_IR 100"),
                         E("ReferencedFileID", rel.split("/")[-1]), E("ReferencedSOPClassUIDInFile", SOP_CT),
                         E("ReferencedSOPInstanceUIDInFile", uid("instance-" + key)),
                         E("ReferencedTransferSyntaxUIDInFile", TS_EXPLICIT_LE), E("InstanceNumber", str(n))])
        return recs

    def encode(offsets: Dict[str, int]) -> Tuple[bytes, List[int]]:
        recs = records(offsets)
        head = (b"\0" * 128 + b"DICM") + file_meta(SOP_DICOMDIR, uid("dicomdir"), TS_EXPLICIT_LE)
        top = [E("FileSetID", "IMAGINGEDGE"),
               E("OffsetOfTheFirstDirectoryRecordOfTheRootDirectoryEntity", offsets.get("patient", 0)),
               E("OffsetOfTheLastDirectoryRecordOfTheRootDirectoryEntity", offsets.get("patient", 0)),
               E("FileSetConsistencyFlag", 0)]
        pre = enc_dataset(top)
        item_bytes = [enc_dataset(r) for r in recs]
        seq_start = len(head) + len(pre)
        pos = seq_start + 12                  # (0004,1220) SQ header: tag 4 + VR 2 + reserved 2 + length 4
        starts = []
        for ib in item_bytes:
            starts.append(pos)
            pos += 8 + len(ib)
        body = b"".join(enc_header(0xFFFEE000, None, len(ib), True, True) + ib for ib in item_bytes)
        sq = enc_header(DICT["DirectoryRecordSequence"][0], "SQ", len(body), True, True) + body
        # every top-level tag sorts before (0004,1220), so it follows them directly
        return head + pre + sq, starts

    _, starts = encode({})
    names = ["patient", "study", "series"] + ["image%d" % (i + 1) for i in range(len(refs))]
    offsets = dict(zip(names, starts))
    data, starts2 = encode(offsets)
    assert starts2 == starts
    return data


MR_TAGS = ("PatientName", "PatientID", "Modality", "Rows", "Columns", "BitsStored")


def mr_ds(key: str, extra: Optional[List] = None, *, pixel_bytes: Optional[bytes] = None, little: bool = True,
          name: str = "Corpus^Phantom", charset: Optional[str] = None, study_desc: str = "Corpus phantom study",
          signed: int = 0) -> List:
    ds = (patient_study(name, charset=charset, study_desc=study_desc) + series(key, "MR", 2, "MR phantom slice")
          + instance(key, SOP_MR) + plane(FLAT_GEOM, 0) + pixel_module(MR_H, MR_W, bits=16, stored=12, signed=signed)
          + [E("ImageType", ["ORIGINAL", "PRIMARY"]),
             E("PixelData", pixel_bytes if pixel_bytes is not None else native_bytes(MR.values, 16, little))])
    return ds + (extra or [])


MR_POINTS = ((0, 0, 0), (0, 29, 39), (0, 7, 11))


def mr_cases() -> None:
    for cid, ts, covers in [
        ("d01-mr-implicit-vr", TS_IMPLICIT, ["Implicit VR Little Endian: no VR in the data set, a reader needs a dictionary"]),
        ("d02-mr-explicit-big-endian", TS_EXPLICIT_BE, ["Explicit VR Big Endian (retired in 2004, still found in archives): every number and pixel word byte-swapped after the file meta"]),
        ("d03-mr-deflated", TS_DEFLATED, ["Deflated Explicit VR Little Endian: everything after the file meta is a raw deflate stream (RFC 1951, no zlib header)"]),
    ]:
        ds = mr_ds(cid, little=ts != TS_EXPLICIT_BE)
        add_case("dicom/%s.dcm" % cid, dicom_file(ds, ts), base_entry(
            cid, covers, ts, SOP_MR, attributes=ds_attr(ds, *MR_TAGS),
            pixel=dict(phantom="mr", rows=MR_H, columns=MR_W, frames=1, samples=1, photometric="MONOCHROME2",
                       bits_allocated=16, bits_stored=12, pixel_representation=0,
                       stored=stored_entry("uint16", MR.values, MR_H, MR_W, 1, MR_POINTS))))

    cid = "d18-no-preamble-no-meta"
    ds = mr_ds(cid)
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_IMPLICIT, preamble=False, meta=False), base_entry(
        cid, ["no 128-byte preamble, no DICM prefix, no file meta: a bare Implicit VR Little Endian data set as old ACR-NEMA-era tools wrote; the transfer syntax must be guessed"],
        TS_IMPLICIT, SOP_MR, preamble=False, file_meta=False, attributes=ds_attr(ds, *MR_TAGS),
        pixel=dict(phantom="mr", rows=MR_H, columns=MR_W, frames=1, samples=1, photometric="MONOCHROME2",
                   bits_allocated=16, bits_stored=12, pixel_representation=0,
                   stored=stored_entry("uint16", MR.values, MR_H, MR_W, 1, MR_POINTS))))

    cid = "d19-meta-without-group-length"
    ds = mr_ds(cid)
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_EXPLICIT_LE, meta_group_length=False), base_entry(
        cid, ["file meta without (0002,0000) File Meta Information Group Length (required, but often missing); the reader must find the end of group 0002 by tag"],
        TS_EXPLICIT_LE, SOP_MR, attributes=ds_attr(ds, *MR_TAGS),
        pixel=dict(phantom="mr", rows=MR_H, columns=MR_W, frames=1, samples=1, photometric="MONOCHROME2",
                   bits_allocated=16, bits_stored=12, pixel_representation=0,
                   stored=stored_entry("uint16", MR.values, MR_H, MR_W, 1, MR_POINTS))))

    cid = "d26-mr-jpeg-lossless-ssss16"
    jpg = jpeg_lossless(MR.values, MR_W, MR_H, 16, 1)
    ds = mr_ds(cid, pixel_bytes=Encap([jpg + (b"\0" if len(jpg) % 2 else b"")]))
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_JPEG_LL14_SV1), base_entry(
        cid, ["JPEG Lossless SV1 at 16-bit precision where the first pixel is 0: its prediction is 2^15, so the difference is "
              "-32768, coded as category SSSS 16 with no additional bits (T.81 H.1.2.2); decoders that read 16 extra bits lose sync"],
        TS_JPEG_LL14_SV1, SOP_MR, attributes=ds_attr(ds, *MR_TAGS),
        pixel=dict(phantom="mr", rows=MR_H, columns=MR_W, frames=1, samples=1, photometric="MONOCHROME2",
                   bits_allocated=16, bits_stored=12, pixel_representation=0,
                   encapsulated={"fragments": 1, "basic_offset_table": [], "jpeg": {"sof": "C3", "precision": 16, "predictor": 1}},
                   stored=stored_entry("uint16", MR.values, MR_H, MR_W, 1, MR_POINTS))))

    cid = "d12-signed-12bit-dirty-high-bits"
    signed = [v - 2048 for v in MR.values]
    raw = [(v & 0x0FFF) | 0xA000 for v in signed]   # bits 12-15 hold 1010, not the sign
    ds = mr_ds(cid, pixel_bytes=struct.pack("<%dH" % len(raw), *raw), signed=1)
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_EXPLICIT_LE), base_entry(
        cid, ["PixelRepresentation 1 (two's complement), BitsStored 12 of 16",
              "bits 12-15 hold 1010 rather than the sign: a reader must mask to BitsStored and sign-extend from bit 11 (HighBit)"],
        TS_EXPLICIT_LE, SOP_MR, attributes=ds_attr(ds, *MR_TAGS, "PixelRepresentation"),
        pixel=dict(phantom="mr", note="stored value = mr phantom - 2048", rows=MR_H, columns=MR_W, frames=1,
                   samples=1, photometric="MONOCHROME2", bits_allocated=16, bits_stored=12, pixel_representation=1,
                   stored=stored_entry("int16", signed, MR_H, MR_W, 1, MR_POINTS))))

    cid = "d25-overlay"
    ov = [1 if (r in (5, 24) and 6 <= c <= 33) or (c in (6, 33) and 5 <= r <= 24) else 0
          for r in range(MR_H) for c in range(MR_W)]
    extra = [E("OverlayRows", MR_H), E("OverlayColumns", MR_W), E("OverlayType", "G"), E("OverlayOrigin", [1, 1]),
             E("OverlayBitsAllocated", 1), E("OverlayBitPosition", 0), E("OverlayDescription", "rectangle"),
             E("OverlayData", pack_bits(ov))]
    ds = mr_ds(cid, extra)
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_EXPLICIT_LE), base_entry(
        cid, ["graphics overlay in repeating group 6000: separate Overlay Data (6000,3000), 1 bit per pixel, least significant bit first"],
        TS_EXPLICIT_LE, SOP_MR, attributes=ds_attr(ds, *MR_TAGS),
        overlay={"group": "6000", "rows": MR_H, "columns": MR_W, "origin": [1, 1],
                 "set_bits": sum(ov), "sha256": sha(bytes(ov)), "canonical": "bit"},
        pixel=dict(phantom="mr", rows=MR_H, columns=MR_W, frames=1, samples=1, photometric="MONOCHROME2",
                   bits_allocated=16, bits_stored=12, pixel_representation=0,
                   stored=stored_entry("uint16", MR.values, MR_H, MR_W, 1, MR_POINTS))))


def charset_cases() -> None:
    def utf8(vr, s):
        return s.encode("utf-8")

    def latin1(vr, s):
        return s.encode("latin-1")

    def iso2022(vr, s):
        # Every component returns to ASCII (ESC ( B) before a ^ or = delimiter, per PS3.5 6.1.2.5.3
        if vr != "PN":
            return s.encode("iso2022_jp") if any(ord(ch) > 127 for ch in s) else s.encode("ascii")
        groups = []
        for g in s.split("="):
            groups.append(b"^".join(p.encode("iso2022_jp") if any(ord(ch) > 127 for ch in p) else p.encode("ascii")
                                    for p in g.split("^")))
        return b"=".join(groups)

    for cid, charset, codec, name, desc, covers in [
        ("d20-charset-utf8", "ISO_IR 192", utf8, "Ærøskøbing^Zoë=山田^太郎=やまだ^たろう",
         "Ünïcödé study 🩻 Ελληνικά Русский",
         ["Specific Character Set ISO_IR 192 (UTF-8): Latin, Greek, Cyrillic, CJK and a 4-byte emoji",
          "PatientName with all three component groups (alphabetic=ideographic=phonetic)"]),
        ("d21-charset-iso2022-jp", ["ISO 2022 IR 6", "ISO 2022 IR 87"], iso2022, "Yamada^Tarou=山田^太郎=やまだ^たろう",
         "Corpus phantom study",
         ["Specific Character Set with ISO 2022 code extensions: JIS X 0208 entered with ESC $ B and left with ESC ( B",
          "the PS3.5 H.3.1 example name, encoded the way the standard shows it"]),
        ("d22-charset-latin1", "ISO_IR 100", latin1, "Buc^Jérôme", "Étude fantôme",
         ["Specific Character Set ISO_IR 100 (ISO 8859-1): bytes above 0x7F that are not UTF-8"]),
    ]:
        ds = mr_ds(cid, name=name, charset=charset, study_desc=desc)
        data = dicom_file(ds, TS_EXPLICIT_LE, codec=codec)
        add_case("dicom/%s.dcm" % cid, data, base_entry(
            cid, covers, TS_EXPLICIT_LE, SOP_MR,
            attributes=ds_attr(ds, "SpecificCharacterSet", "PatientName", "StudyDescription"),
            raw_patient_name_hex=codec("PN", name).hex(),
            pixel=dict(phantom="mr", rows=MR_H, columns=MR_W, frames=1, samples=1, photometric="MONOCHROME2",
                       bits_allocated=16, bits_stored=12, pixel_representation=0,
                       stored=stored_entry("uint16", MR.values, MR_H, MR_W, 1, MR_POINTS))))


def ct_slice_ds(key: str, pixel, k: int = 2, extra: Optional[List] = None) -> List:
    return (patient_study() + series(key, "CT", 3, "Single CT slice") + instance(key, SOP_CT)
            + plane(CT_GEOM, k) + pixel_module(NY, NX, **CT_PIX) + CT_RESCALE
            + [E("ImageType", ["ORIGINAL", "PRIMARY", "AXIAL"]), E("PixelData", pixel)] + (extra or []))


CT_POINTS = ((0, 4, 3), (0, 0, 0), (0, 12, 16), (0, 23, 31))


def ct_slice_cases() -> None:
    k = 2
    vals = CT_STORED[k]
    pix = dict(phantom="ct", slice_index=k, rows=NY, columns=NX, frames=1, samples=1, photometric="MONOCHROME2",
               bits_allocated=16, bits_stored=12, pixel_representation=0,
               rescale={"slope": 1, "intercept": -1024},
               hu_sha256=sha(canonical("int16", slice_of(CT, k))))

    cid = "d04-ct-rle"
    frag = rle_frame(rle_planes_u16(vals), NX)
    ds = ct_slice_ds(cid, Encap([frag]))
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_RLE), base_entry(
        cid, ["RLE Lossless: 16-bit pixels as two PackBits segments (high bytes, then low bytes), each row encoded separately",
              "encapsulated pixel data with an empty Basic Offset Table and one fragment"],
        TS_RLE, SOP_CT, attributes=ds_attr(ds, "Rows", "Columns", "RescaleIntercept"),
        pixel=dict(pix, encapsulated={"fragments": 1, "basic_offset_table": [], "rle_segments": 2},
                   stored=stored_entry("uint16", vals, NY, NX, 1, CT_POINTS))))

    cid = "d05-ct-jpeg-lossless-sv1"
    jpg = jpeg_lossless(vals, NX, NY, 12, 1)
    ds = ct_slice_ds(cid, Encap([jpg + (b"\0" if len(jpg) % 2 else b"")]))
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_JPEG_LL14_SV1), base_entry(
        cid, ["JPEG Lossless process 14, selection value 1 (the DICOM default lossless JPEG): SOF3, 12-bit precision, Huffman table built for this image"],
        TS_JPEG_LL14_SV1, SOP_CT, attributes=ds_attr(ds, "Rows", "Columns", "RescaleIntercept"),
        pixel=dict(pix, encapsulated={"fragments": 1, "basic_offset_table": [], "jpeg": {"sof": "C3", "precision": 12, "predictor": 1}},
                   stored=stored_entry("uint16", vals, NY, NX, 1, CT_POINTS))))

    cid = "d06-ct-jpeg-lossless-fragmented"
    jpg = jpeg_lossless(vals, NX, NY, 16, 7)
    if len(jpg) % 2:
        jpg += b"\0"
    cut1, cut2 = (len(jpg) // 3) & ~1, (2 * len(jpg) // 3) & ~1
    ds = ct_slice_ds(cid, Encap([jpg[:cut1], jpg[cut1:cut2], jpg[cut2:]]))
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_JPEG_LL14), base_entry(
        cid, ["JPEG Lossless process 14 with predictor 7 ((Ra+Rb)/2), 16-bit precision",
              "one frame split across three fragments: the codestream must be joined before decoding"],
        TS_JPEG_LL14, SOP_CT, attributes=ds_attr(ds, "Rows", "Columns", "RescaleIntercept"),
        pixel=dict(pix, encapsulated={"fragments": 3, "basic_offset_table": [], "jpeg": {"sof": "C3", "precision": 16, "predictor": 7}},
                   stored=stored_entry("uint16", vals, NY, NX, 1, CT_POINTS))))

    cid = "d11-palette-color"
    idx = [min(255, max(0, v >> 4)) for v in vals]
    red = [i * 257 for i in range(256)]
    green = [(255 - i) * 257 for i in range(256)]
    blue = [((i * 7) % 256) * 257 for i in range(256)]
    ds = (patient_study() + series(cid, "OT", 4, "Palette colour") + instance(cid, SOP_SC)
          + pixel_module(NY, NX, photometric="PALETTE COLOR", bits=8)
          + [E("RedPaletteColorLookupTableDescriptor", [256, 0, 16]),
             E("GreenPaletteColorLookupTableDescriptor", [256, 0, 16]),
             E("BluePaletteColorLookupTableDescriptor", [256, 0, 16]),
             E("RedPaletteColorLookupTableData", red), E("GreenPaletteColorLookupTableData", green),
             E("BluePaletteColorLookupTableData", blue), E("PixelData", native_bytes(idx, 8, True), "OB")])
    rgb = [(red[i] >> 8, green[i] >> 8, blue[i] >> 8) for i in idx]
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_EXPLICIT_LE), base_entry(
        cid, ["PALETTE COLOR: 8-bit indices into 256-entry, 16-bit red/green/blue lookup tables (descriptor 256\\0\\16)"],
        TS_EXPLICIT_LE, SOP_SC, attributes=ds_attr(ds, "PhotometricInterpretation", "RedPaletteColorLookupTableDescriptor"),
        pixel=dict(phantom="ct", note="index = min(255, (HU + 1024) >> 4) of ct slice 2", rows=NY, columns=NX,
                   frames=1, samples=1, photometric="PALETTE COLOR", bits_allocated=8, bits_stored=8,
                   pixel_representation=0, stored=stored_entry("uint8", idx, NY, NX, 1, CT_POINTS),
                   rgb_after_lut=stored_entry("rgb8", rgb, NY, NX, 1, CT_POINTS),
                   lut_sha256=sha(struct.pack("<768H", *(red + green + blue))))))


def ybr_full(r: int, g: int, b: int) -> Tuple[int, int, int]:
    """PS3.3 C.7.6.3.1.2, rounded half up and clamped."""
    def q(x: float) -> int:
        return max(0, min(255, int(math.floor(x + 0.5))))
    return (q(0.299 * r + 0.587 * g + 0.114 * b), q(-0.168736 * r - 0.331264 * g + 0.5 * b + 128),
            q(0.5 * r - 0.418688 * g - 0.081312 * b + 128))


RGB_POINTS = ((0, 0, 0), (0, 14, 19), (0, 3, 7))


def colour_cases() -> None:
    def sc(cid: str, pixel_elem, photometric: str, planar: int, rows: int = RGB_H, cols: int = RGB_W) -> List:
        return (patient_study() + series(cid, "OT", 5, "Colour image") + instance(cid, SOP_SC)
                + pixel_module(rows, cols, samples=3, photometric=photometric, bits=8, planar=planar) + [pixel_elem])

    interleaved = bytes(c for v in RGB.values for c in v)
    planes = b"".join(bytes(v[c] for v in RGB.values) for c in range(3))
    for cid, data, planar, covers in [
        ("d07-rgb-interleaved", interleaved, 0, ["RGB, PlanarConfiguration 0: R G B R G B ..."]),
        ("d08-rgb-planar", planes, 1, ["RGB, PlanarConfiguration 1: all red, then all green, then all blue"]),
    ]:
        ds = sc(cid, E("PixelData", data, "OB"), "RGB", planar)
        add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_EXPLICIT_LE), base_entry(
            cid, covers, TS_EXPLICIT_LE, SOP_SC, attributes=ds_attr(ds, "PhotometricInterpretation", "PlanarConfiguration"),
            pixel=dict(phantom="rgb", rows=RGB_H, columns=RGB_W, frames=1, samples=3, photometric="RGB",
                       bits_allocated=8, bits_stored=8, pixel_representation=0, planar_configuration=planar,
                       stored=stored_entry("rgb8", RGB.values, RGB_H, RGB_W, 1, RGB_POINTS))))

    cid = "d09-rgb-rle"
    ds = sc(cid, E("PixelData", Encap([rle_frame(rle_planes_rgb(RGB.values), RGB_W)])), "RGB", 0)
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_RLE), base_entry(
        cid, ["RLE Lossless colour: three segments (R, G, B); PlanarConfiguration says 0 but RLE always stores planes, which readers must ignore"],
        TS_RLE, SOP_SC, attributes=ds_attr(ds, "PhotometricInterpretation"),
        pixel=dict(phantom="rgb", rows=RGB_H, columns=RGB_W, frames=1, samples=3, photometric="RGB",
                   bits_allocated=8, bits_stored=8, pixel_representation=0, planar_configuration=0,
                   encapsulated={"fragments": 1, "basic_offset_table": [], "rle_segments": 3},
                   stored=stored_entry("rgb8", RGB.values, RGB_H, RGB_W, 1, RGB_POINTS))))

    cid = "d10-ybr-full"
    ybr = [ybr_full(*v) for v in RGB.values]
    ds = sc(cid, E("PixelData", bytes(c for v in ybr for c in v), "OB"), "YBR_FULL", 0)
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_EXPLICIT_LE), base_entry(
        cid, ["YBR_FULL uncompressed: Y, Cb, Cr per pixel; a reader that ignores PhotometricInterpretation shows wrong colours"],
        TS_EXPLICIT_LE, SOP_SC, attributes=ds_attr(ds, "PhotometricInterpretation"),
        pixel=dict(phantom="rgb", note="stored = PS3.3 C.7.6.3.1.2 RGB->YBR_FULL of the rgb phantom, rounded; converting back is within 1-2 of the phantom",
                   rows=RGB_H, columns=RGB_W, frames=1, samples=3, photometric="YBR_FULL", bits_allocated=8,
                   bits_stored=8, pixel_representation=0, planar_configuration=0,
                   stored=stored_entry("ybr8", ybr, RGB_H, RGB_W, 1, RGB_POINTS))))

    cid = "d24-odd-length-rgb"
    tiny = [((r * 3 + c) * 28, 255 - (r * 3 + c) * 28, 128) for r in range(3) for c in range(3)]
    ds = sc(cid, E("PixelData", bytes(ch for v in tiny for ch in v), "OB"), "RGB", 0, rows=3, cols=3)
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_EXPLICIT_LE), base_entry(
        cid, ["3x3 RGB: 27 bytes of pixel data padded to an even 28; the pad byte is not a pixel"],
        TS_EXPLICIT_LE, SOP_SC, attributes=ds_attr(ds, "Rows", "Columns"),
        pixel=dict(phantom=None, note="9 pixels: ((r*3+c)*28, 255-(r*3+c)*28, 128)", rows=3, columns=3, frames=1,
                   samples=3, photometric="RGB", bits_allocated=8, bits_stored=8, pixel_representation=0,
                   planar_configuration=0, value_length=28,
                   stored=stored_entry("rgb8", tiny, 3, 3, 1, ((0, 2, 2),)))))


def multiframe_cases() -> None:
    order = list(range(NZ - 1, -1, -1))      # frame 1 is the highest slice
    frames = [CT_STORED[k] for k in order]
    flat = [v for f in frames for v in f]

    def enhanced(cid: str, pixel, undefined: bool) -> List:
        shared = Seq([[
            E("PixelMeasuresSequence", Seq([[E("PixelSpacing", [fmt(CT_GEOM.spacing[1]), fmt(CT_GEOM.spacing[0])]),
                                             E("SliceThickness", fmt(CT_GEOM.spacing[2]))]])),
            E("PlaneOrientationSequence", Seq([[E("ImageOrientationPatient",
                                                  [fmt(x) for x in CT_GEOM.dirs[0]] + [fmt(x) for x in CT_GEOM.dirs[1]])]])),
            E("PixelValueTransformationSequence", Seq([[E("RescaleIntercept", "-1024"), E("RescaleSlope", "1"),
                                                        E("RescaleType", "HU")]])),
        ]], undefined=undefined, item_undefined=undefined)
        per = Seq([[
            E("FrameContentSequence", Seq([[E("StackID", "1"), E("InStackPositionNumber", k + 1),
                                            E("DimensionIndexValues", [1, k + 1])]], undefined, undefined)),
            E("PlanePositionSequence", Seq([[E("ImagePositionPatient", [fmt(x) for x in CT_GEOM.position(k)])]],
                                           undefined, undefined)),
        ] for k in order], undefined=undefined, item_undefined=undefined)
        return (patient_study() + series(cid, "CT", 6, "Enhanced CT, all slices in one file")
                + instance(cid, SOP_ENHANCED_CT)
                + pixel_module(NY, NX, frames=NZ, **CT_PIX)
                + [E("ImageType", ["ORIGINAL", "PRIMARY", "VOLUME", "NONE"]), E("FrameOfReferenceUID", FOR_UID),
                   E("PositionReferenceIndicator", ""), E("AcquisitionDateTime", "20260101090000"),
                   E("SharedFunctionalGroupsSequence", shared), E("PerFrameFunctionalGroupsSequence", per),
                   E("PixelData", pixel)])

    pix = dict(phantom="ct", rows=NY, columns=NX, frames=NZ, samples=1, photometric="MONOCHROME2",
               bits_allocated=16, bits_stored=12, pixel_representation=0, frame_slice_index=order,
               rescale={"slope": 1, "intercept": -1024}, hu_sha256_by_position=sha(CT.canonical()),
               affine_lps=clean(CT_GEOM.lps()))
    pts = ((0, 4, 3), (5, 4, 3), (2, 12, 16))

    cid = "d13-enhanced-ct-multiframe"
    ds = enhanced(cid, native_bytes(flat, 16, True), True)
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_EXPLICIT_LE), base_entry(
        cid, ["Enhanced CT: 6 frames in one file, geometry in Shared and Per-frame Functional Groups (not top-level)",
              "frames stored from the highest slice down; InStackPositionNumber and ImagePositionPatient give the order",
              "sequences and items of undefined length, closed by delimitation items"],
        TS_EXPLICIT_LE, SOP_ENHANCED_CT, attributes=ds_attr(ds, "NumberOfFrames", "Rows", "Columns"),
        pixel=dict(pix, stored=stored_entry("uint16", flat, NY, NX, NZ, pts))))

    cid = "d14-enhanced-ct-rle-offset-table"
    frags = [rle_frame(rle_planes_u16(f), NX) for f in frames]
    bot, pos = [], 0
    for fr in frags:
        bot.append(pos)
        pos += 8 + len(fr)
    ds = enhanced(cid, Encap(frags, bot), False)
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_RLE), base_entry(
        cid, ["multi-frame RLE Lossless, one fragment per frame",
              "Basic Offset Table filled in: each offset is from the first byte of the first fragment's item tag"],
        TS_RLE, SOP_ENHANCED_CT, attributes=ds_attr(ds, "NumberOfFrames"),
        pixel=dict(pix, encapsulated={"fragments": NZ, "basic_offset_table": bot, "rle_segments": 2},
                   stored=stored_entry("uint16", flat, NY, NX, NZ, pts))))

    cid = "d15-enhanced-ct-jpeg-extended-offset-table"
    frags = []
    for f in frames:
        j = jpeg_lossless(f, NX, NY, 12, 1)
        frags.append(j + (b"\0" if len(j) % 2 else b""))
    eot, lengths, pos = [], [], 0
    for fr in frags:
        eot.append(pos)
        lengths.append(len(fr))
        pos += 8 + len(fr)
    ds = enhanced(cid, Encap(frags), False) + [E("ExtendedOffsetTable", struct.pack("<%dQ" % NZ, *eot)),
                                               E("ExtendedOffsetTableLengths", struct.pack("<%dQ" % NZ, *lengths))]
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_JPEG_LL14_SV1), base_entry(
        cid, ["multi-frame JPEG Lossless SV1, one fragment per frame",
              "empty Basic Offset Table with Extended Offset Table (7FE0,0001) and Extended Offset Table Lengths (7FE0,0002), 64-bit (VR OV), added in 2019"],
        TS_JPEG_LL14_SV1, SOP_ENHANCED_CT, attributes=ds_attr(ds, "NumberOfFrames"),
        pixel=dict(pix, encapsulated={"fragments": NZ, "basic_offset_table": [], "extended_offset_table": eot,
                                      "extended_offset_table_lengths": lengths,
                                      "jpeg": {"sof": "C3", "precision": 12, "predictor": 1}},
                   stored=stored_entry("uint16", flat, NY, NX, NZ, pts))))


def special_cases() -> None:
    cid = "d16-segmentation-1bit"
    ds = (patient_study() + series(cid, "SEG", 7, "Binary segmentation") + instance(cid, SOP_SEG)
          + pixel_module(SEG_H, SEG_W, bits=1, frames=SEG_F)
          + [E("ImageType", ["DERIVED", "PRIMARY"]), E("SegmentationType", "BINARY"), E("ContentLabel", "PHANTOM"),
             E("ContentDescription", "synthetic mask"), E("ContentCreatorName", "Corpus^Builder"),
             E("FrameOfReferenceUID", FOR_UID), E("LossyImageCompression", "00"),
             E("SegmentSequence", Seq([[E("SegmentNumber", 1), E("SegmentLabel", "stripes"),
                                        E("SegmentAlgorithmType", "MANUAL")]])),
             E("PerFrameFunctionalGroupsSequence", Seq([[E("SegmentIdentificationSequence",
                                                           Seq([[E("ReferencedSegmentNumber", 1)]]))]
                                                       for _ in range(SEG_F)])),
             E("PixelData", pack_bits(SEG.values), "OB")])
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_EXPLICIT_LE), base_entry(
        cid, ["BitsAllocated 1 (Segmentation): pixels packed 8 per byte, least significant bit first",
              "7x5 frames are 35 bits, so frames 2 and 3 start in the middle of a byte; frames are not padded",
              "3 frames x 35 bits = 105 bits = 14 bytes (already even)"],
        TS_EXPLICIT_LE, SOP_SEG, attributes=ds_attr(ds, "NumberOfFrames", "BitsAllocated", "SegmentationType"),
        pixel=dict(phantom="seg", rows=SEG_H, columns=SEG_W, frames=SEG_F, samples=1, photometric="MONOCHROME2",
                   bits_allocated=1, bits_stored=1, pixel_representation=0, value_length=14,
                   stored=stored_entry("bit", SEG.values, SEG_H, SEG_W, SEG_F, ((0, 0, 0), (1, 0, 0), (2, 4, 6))))))

    cid = "d17-float-pixel-data"
    ds = (patient_study() + series(cid, "MR", 8, "Parametric map") + instance(cid, SOP_PMAP)
          + [E("SamplesPerPixel", 1), E("PhotometricInterpretation", "MONOCHROME2"), E("Rows", 16), E("Columns", 16),
             E("BitsAllocated", 32), E("NumberOfFrames", "1"), E("ImageType", ["DERIVED", "PRIMARY"]),
             E("FrameOfReferenceUID", uid("frame-of-reference-fmri")), E("ContentLabel", "MAP"),
             E("FloatPixelData", list(FLOAT2D.values))])
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_EXPLICIT_LE), base_entry(
        cid, ["Float Pixel Data (7FE0,0008), VR OF, 32-bit IEEE floats: no (7FE0,0010) at all, and no BitsStored/HighBit/PixelRepresentation"],
        TS_EXPLICIT_LE, SOP_PMAP, attributes=ds_attr(ds, "BitsAllocated", "Rows", "Columns"),
        pixel=dict(phantom="float2d", element="7FE00008", rows=16, columns=16, frames=1, samples=1,
                   photometric="MONOCHROME2", bits_allocated=32,
                   stored=stored_entry("float32", FLOAT2D.values, 16, 16, 1, ((0, 0, 0), (0, 15, 15), (0, 3, 9))))))

    cid = "d23-sequences-private-vrs"
    inner_implicit = enc_dataset([E("ReferencedSOPClassUID", SOP_MR), E("ReferencedSOPInstanceUID", uid("ref-un")),
                                  E((0x0029, 0x0010), "FILECORPUS TEST", "LO")], explicit=False)
    un_items = (enc_header(0xFFFEE000, None, UNDEFINED, False, True) + inner_implicit
                + enc_header(0xFFFEE00D, None, 0, False, True))
    ut = "".join("Line %03d of an unlimited text value.\r\n" % n for n in range(40))
    private = [
        E((0x0029, 0x0010), "FILECORPUS TEST", "LO"),
        E((0x0029, 0x1001), [1.5, -2.25], "FD"),
        E((0x0029, 0x1002), [-9007199254740993], "SV"),
        E((0x0029, 0x1003), [18446744073709551615], "UV"),
        E((0x0029, 0x1004), [0x00100010, 0x7FE00010], "AT"),
        E((0x0029, 0x1005), [-1, 32767, -32768], "SS"),
        E((0x0029, 0x1006), ut, "UT"),
        E((0x0029, 0x1007), "A" * 70 + "\\second value", "UC"),
        E((0x0029, 0x1008), "https://example.com/corpus?x=1&y=2", "UR"),
        E((0x0029, 0x1009), [0.25, -0.125], "FL"),
        E((0x0029, 0x100A), bytes(range(7)), "OB"),
        E((0x0029, 0x1010), Seq([[E((0x0029, 0x0010), "FILECORPUS TEST", "LO"),
                                  E((0x0029, 0x1001), [42.0], "FD")]], undefined=True, item_undefined=True), "SQ"),
        E((0x0029, 0x1020), ("UNDEFINED-UN", un_items), "UN"),
    ]
    refs = Seq([
        [E("ReferencedSOPClassUID", SOP_MR), E("ReferencedSOPInstanceUID", uid("instance-d01-mr-implicit-vr"))],
        [E("ReferencedSOPClassUID", SOP_ENHANCED_CT), E("ReferencedSOPInstanceUID", uid("instance-d13-enhanced-ct-multiframe")),
         E("ReferencedFrameNumber", ["1", "3"]),
         E("ReferencedImageSequence", Seq([[E("ReferencedSOPClassUID", SOP_CT),
                                            E("ReferencedSOPInstanceUID", uid("instance-ct-series-1"))]], True, False))],
        [],
    ], undefined=True, item_undefined=True)
    extra = [
        E("ReferencedImageSequence", refs),
        E((0x0008, 0x1115), Seq([]), "SQ"),                       # Referenced Series Sequence, empty
        E("AcquisitionDateTime", "20260101090000.123456+0100"),
        E("PatientAge", "035Y"), E("PatientWeight", "70.5"),
        E("FrameIncrementPointer", [DICT["NumberOfFrames"][0]]),
        E("LongCodeValue", "a code value longer than sixteen characters"),
        E("RetrieveURL", "https://example.com/wado?study=1"),
        E("ImageComments", b"stored with VR UN ", "UN"),
    ] + private
    ds = mr_ds(cid, extra)
    add_case("dicom/%s.dcm" % cid, dicom_file(ds, TS_EXPLICIT_LE), base_entry(
        cid, ["sequence and items of undefined length, a nested sequence, an empty item and an empty sequence",
              "private creator block (0029,0010) 'FILECORPUS TEST' with FD, SV, UV, AT, SS, UT, UC, UR, FL and OB elements",
              "private sequence of undefined length",
              "private element with VR UN and undefined length holding Implicit VR items (PS3.5 6.2.2): must be parsed as a sequence",
              "a standard attribute, ImageComments, written with VR UN",
              "DT with fraction and UTC offset, AS, multi-valued IS and AT"],
        TS_EXPLICIT_LE, SOP_MR,
        attributes=dict(ds_attr(ds, "PatientName", "AcquisitionDateTime", "PatientAge", "LongCodeValue", "RetrieveURL"),
                        **{"00291001": [1.5, -2.25], "00291002": [-9007199254740993], "00291003": [18446744073709551615],
                           "00291004": ["00100010", "7FE00010"], "00291005": [-1, 32767, -32768],
                           "00291007": ["A" * 70, "second value"], "00291009": [0.25, -0.125],
                           "0029100A": (bytes(range(7)) + b"\0").hex(), "00204000": "stored with VR UN"}),
        sequences={"ReferencedImageSequence": {"items": 3, "item_element_counts": [2, 4, 0],
                                               "nested_ReferencedSOPInstanceUID": uid("instance-ct-series-1")},
                   "00081115": {"items": 0},
                   "00291010": {"items": 1},
                   "00291020": {"vr": "UN", "items": 1, "parse_as": "implicit VR little endian",
                                "item_ReferencedSOPInstanceUID": uid("ref-un")}},
        pixel=dict(phantom="mr", rows=MR_H, columns=MR_W, frames=1, samples=1, photometric="MONOCHROME2",
                   bits_allocated=16, bits_stored=12, pixel_representation=0,
                   stored=stored_entry("uint16", MR.values, MR_H, MR_W, 1, MR_POINTS))))


# ================================================================ volume formats

DT_NIFTI = {"uint8": (2, 8), "int16": (4, 16), "float32": (16, 32), "rgb8": (128, 24), "uint16": (512, 16)}
VOLUME_CASES: List[Dict] = []
VOLUME_FILES: Dict[str, bytes] = {}


def stored_bytes(dtype: str, values: Sequence, little: bool = True) -> bytes:
    if dtype == "rgb8":
        return bytes(c for v in values for c in v)
    return struct.pack(("<" if little else ">") + "%d%s" % (len(values), PACK[dtype]), *values)


def add_volume(cid: str, fmt_name: str, files: Dict[str, bytes], phantom: Phantom, covers: List[str], *,
               stored_dtype: Optional[str] = None, stored_values: Optional[Sequence] = None,
               scaling: Optional[Dict] = None, geometry: Optional[Dict] = None, **extra) -> None:
    for rel, data in files.items():
        VOLUME_FILES[rel] = data
    stored_dtype = stored_dtype or phantom.dtype
    stored_values = phantom.values if stored_values is None else stored_values
    e = {"id": cid, "format": fmt_name, "covers": covers, "synthetic": True,
         "files": [{"file": rel, "bytes": len(d), "sha256": sha(d)} for rel, d in files.items()],
         "phantom": phantom.name, "dims": list(phantom.dims),
         "stored": {"dtype": stored_dtype, "sha256": sha(canonical(stored_dtype, stored_values))},
         "value_sha256": sha(phantom.canonical())}
    if scaling:
        e["scaling"] = scaling
    if geometry:
        e["geometry"] = geometry
    e.update(extra)
    VOLUME_CASES.append(e)


def oriented(g: Geometry, **kw) -> Dict:
    d = {"affine_ras": clean(g.ras()), "affine_lps": clean(g.lps()), "spacing": list(g.spacing)}
    d.update(kw)
    return d


# ---------------------------------------------------------------- NIfTI-1 / NIfTI-2 / Analyze 7.5

N1_FMT = "i10s18sihBB8h3fhhhh8ffffhBBffffii80s24shh6f12f16s4s"
N2_FMT = "i8shh8q3d8dqddddddqq80s24sii3d3d4d4d4diii16sB15s"
ANALYZE_FMT = "i10s18sihBB8h4s8shhhh8ff3fffffii80s24sB10s10s10s10s10s10s3s8i"
assert struct.calcsize("<" + N1_FMT) == 348 and struct.calcsize("<" + N2_FMT) == 540
assert struct.calcsize("<" + ANALYZE_FMT) == 348


def nifti_geometry(g: Geometry, dims: Tuple[int, ...], qform_code: int, sform_code: int,
                   sform: Optional[List[List[float]]] = None):
    b, c, d, qfac = quatern(ras_rotation(g))
    ras = g.ras()
    q = (b, c, d, ras[0][3], ras[1][3], ras[2][3])
    s = sform or ras
    srows = [x for r in range(3) for x in s[r]]
    pixdim = [qfac] + list(g.spacing) + [0.0] * 4
    return q, srows, pixdim


def nifti1(phantom: Phantom, g: Geometry, *, stored_dtype: Optional[str] = None, values=None, little: bool = True,
           pair: bool = False, qform_code: int = 1, sform_code: int = 0, sform=None, slope: float = 1.0,
           inter: float = 0.0, extension: Optional[bytes] = None, intent=(0, b""), tr: float = 0.0,
           slice_info=None, cal=(0.0, 0.0), descrip: bytes = b"file-corpus imaging-edge synthetic phantom"):
    dtype = stored_dtype or phantom.dtype
    values = phantom.values if values is None else values
    code, bitpix = DT_NIFTI[dtype]
    dims = list(phantom.dims)
    dim = [len(dims)] + dims + [1] * (7 - len(dims))
    q, srows, pixdim = nifti_geometry(g, phantom.dims, qform_code, sform_code, sform)
    if len(dims) == 4:
        pixdim[4] = tr
    ext = b""
    if extension is not None:
        payload = extension
        esize = (8 + len(payload) + 15) // 16 * 16
        ext = struct.pack("<ii" if little else ">ii", esize, 6) + payload + b"\0" * (esize - 8 - len(payload))
    vox_offset = 0.0 if pair else float(352 + len(ext))
    dim_info, slice_start, slice_end, slice_code, slice_duration = slice_info or (0, 0, 0, 0, 0.0)
    xyzt = 2 | (8 if len(dims) == 4 else 0)
    e = "<" if little else ">"
    hdr = struct.pack(e + N1_FMT, 348, b"", b"", 0, 0, ord("r"), dim_info, *dim, 0.0, 0.0, 0.0, intent[0],
                      code, bitpix, slice_start, *pixdim, vox_offset, slope, inter, slice_end, slice_code, xyzt,
                      cal[1], cal[0], slice_duration, 0.0, 0, 0, descrip, b"", qform_code, sform_code, *q, *srows,
                      intent[1], b"ni1\0" if pair else b"n+1\0")
    data = stored_bytes(dtype, values, little)
    if pair:
        return hdr + b"\0\0\0\0", data
    extender = b"\1\0\0\0" if ext else b"\0\0\0\0"
    return hdr + extender + ext + data


def nifti2(phantom: Phantom, g: Geometry) -> bytes:
    code, bitpix = DT_NIFTI[phantom.dtype]
    dims = list(phantom.dims)
    dim = [len(dims)] + dims + [1] * (7 - len(dims))
    q, srows, pixdim = nifti_geometry(g, phantom.dims, 1, 1)
    hdr = struct.pack("<" + N2_FMT, 540, b"n+2\0\r\n\x1a\n", code, bitpix, *dim, 0.0, 0.0, 0.0, *pixdim, 544,
                      1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0, b"file-corpus imaging-edge NIfTI-2", b"", 1, 1, *q,
                      *srows, 0, 2, 0, b"", 0, b"")
    return hdr + b"\0\0\0\0" + stored_bytes(phantom.dtype, phantom.values)


def analyze(phantom: Phantom, g: Geometry, origin_voxel: Tuple[int, int, int]) -> Tuple[bytes, bytes]:
    code, bitpix = DT_NIFTI[phantom.dtype]
    dims = list(phantom.dims)
    dim = [len(dims)] + dims + [1] * (7 - len(dims))
    pixdim = [0.0] + list(g.spacing) + [0.0] * 4
    lo, hi = min(phantom.values), max(phantom.values)
    originator = struct.pack("<3h", *origin_voxel) + b"\0\0\0\0"
    hdr = struct.pack("<" + ANALYZE_FMT, 348, b"dsr", b"phantom_ct", 16384, 0, ord("r"), 0, *dim, b"mm", b"",
                      0, code, bitpix, 0, *pixdim, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, hi, lo,
                      b"file-corpus imaging-edge Analyze 7.5", b"", 0, originator, b"", b"", b"", b"", b"", b"",
                      0, 0, 0, 0, 0, 0, 0, 0)
    return hdr, stored_bytes(phantom.dtype, phantom.values)


def nifti_cases() -> None:
    ct_geo = oriented(CT_GEOM)
    a = nifti1(CT, CT_GEOM, qform_code=1, sform_code=0)
    add_volume("v01-nifti1-ct-qform", "NIfTI-1", {"nifti/v01-ct-qform.nii": a}, CT,
               ["single-file NIfTI-1 (n+1), int16, little endian",
                "orientation only in the quaternion (qform_code 1, sform_code 0), oblique by atan(3/4)"],
               geometry=dict(ct_geo, source="qform"))
    add_volume("v02-nifti1-ct-gzip", "NIfTI-1 (gzip)", {"nifti/v02-ct-qform.nii.gz": gzip_bytes(a, "v02-ct-qform.nii")}, CT,
               ["v01 compressed with gzip (.nii.gz), as most tools write NIfTI"], geometry=dict(ct_geo, source="qform"))
    hdr, img = nifti1(CT, CT_GEOM, pair=True, qform_code=1, sform_code=1)
    add_volume("v03-nifti1-ct-pair", "NIfTI-1 (.hdr/.img)", {"nifti/v03-ct-pair.hdr": hdr, "nifti/v03-ct-pair.img": img}, CT,
               ["two-file NIfTI-1 (magic ni1, vox_offset 0): the header names no data file; readers pair them by name",
                "qform and sform both set and equal"], geometry=dict(ct_geo, source="sform"))
    add_volume("v04-nifti1-ct-big-endian", "NIfTI-1", {"nifti/v04-ct-big-endian.nii": nifti1(CT, CT_GEOM, little=False, sform_code=1)}, CT,
               ["big-endian NIfTI-1: detected from sizeof_hdr reading as 348 only when byte-swapped"],
               geometry=dict(ct_geo, source="sform"), endian="big")
    scaled = [(v + 1024) * 2 for v in CT.values]
    v05 = nifti1(CT, CT_GEOM, values=scaled, qform_code=0, sform_code=2, slope=0.5, inter=-1024.0,
                 extension=b"imaging-edge: stored = (HU + 1024) * 2; scl_slope 0.5, scl_inter -1024\0")
    vox_offset = int(struct.unpack_from("<f", v05, 108)[0])
    add_volume("v05-nifti1-ct-scaled-extension", "NIfTI-1", {"nifti/v05-ct-scaled-extension.nii": v05}, CT,
               ["scl_slope 0.5 and scl_inter -1024: stored integers are not Hounsfield units until scaled",
                "orientation only in sform (qform_code 0, sform_code 2 aligned)",
                "a header extension (ecode 6, comment; esize a multiple of 16) pushes vox_offset to %d" % vox_offset],
               stored_dtype="int16", stored_values=scaled, scaling={"slope": 0.5, "inter": -1024.0},
               geometry=dict(ct_geo, source="sform"), vox_offset=vox_offset)
    add_volume("v06-nifti1-fmri-4d", "NIfTI-1",
               {"nifti/v06-fmri-4d.nii": nifti1(FMRI, FMRI_GEOM, qform_code=1, sform_code=1, tr=2.0,
                                                 slice_info=(1 | 2 << 2 | 3 << 4, 0, 3, 1, 0.5))}, FMRI,
               ["4-D float32 time series: dim[4]=3, TR 2 s in pixdim[4], xyzt_units mm+s",
                "dim_info (freq 1, phase 2, slice 3), slice_code 1 (sequential increasing), slice_duration 0.5 s"],
               geometry=oriented(FMRI_GEOM, source="sform", tr_seconds=2.0))
    add_volume("v07-nifti1-rgb24", "NIfTI-1", {"nifti/v07-rgb24.nii": nifti1(RGB, FLAT_GEOM, qform_code=0, sform_code=2)}, RGB,
               ["datatype 128 (RGB24): three bytes per voxel, interleaved"],
               geometry=oriented(FLAT_GEOM, source="sform"))
    shifted = clean(FLAT_GEOM.ras())
    s_ras = [row[:] for row in clean(CT_GEOM.ras())]
    s_ras[0][3] += 10.0
    add_volume("v08-nifti1-label-qform-sform-differ", "NIfTI-1",
               {"nifti/v08-label-qform-sform-differ.nii": nifti1(
                   LABEL, CT_GEOM, qform_code=1, sform_code=4, sform=s_ras, intent=(1002, b"labels"), cal=(0.0, 3.0))},
               LABEL, ["uint8 label map, intent_code 1002 (NIFTI_INTENT_LABEL), intent_name 'labels', cal_min/max 0/3",
                       "qform (scanner) and sform (code 4, MNI) disagree by 10 mm in x: nibabel, ITK and FSL use the sform"],
               geometry=dict(ct_geo, source="qform", affine_ras_sform=s_ras, sform_code=4, qform_code=1))
    add_volume("v09-nifti2-ct", "NIfTI-2", {"nifti/v09-ct-nifti2.nii": nifti2(CT, CT_GEOM)}, CT,
               ["NIfTI-2: 540-byte header, 64-bit dims and doubles, magic n+2 with the \\r\\n\\x1a\\n guard bytes, vox_offset 544"],
               geometry=dict(ct_geo, source="sform"))
    hdr, img = analyze(CT, CT_GEOM, (17, 13, 3))
    add_volume("v10-analyze75-ct", "Analyze 7.5", {"analyze/v10-ct.hdr": hdr, "analyze/v10-ct.img": img}, CT,
               ["Analyze 7.5 (.hdr/.img): no orientation at all, only voxel sizes; SPM's origin voxel (17, 13, 3, 1-based) in the originator field",
                "same 348-byte size as NIfTI-1 but no magic; a NIfTI reader must not assume an affine"],
               geometry={"spacing": list(CT_GEOM.spacing), "orientation": None, "spm_origin_voxel": [17, 13, 3]})


# ---------------------------------------------------------------- MetaImage (ITK MetaIO)

MET_TYPE = {"int16": "MET_SHORT", "uint8": "MET_UCHAR", "float32": "MET_FLOAT", "rgb8": "MET_UCHAR"}


def metaimage_header(phantom: Phantom, g: Geometry, data_file: str, *, msb: bool = False,
                     compressed_size: Optional[int] = None) -> bytes:
    nd = len(phantom.dims)
    dirs = [g.dirs[a][r] for a in range(3) for r in range(3)]
    lines = ["ObjectType = Image", "NDims = %d" % nd, "BinaryData = True",
             "BinaryDataByteOrderMSB = %s" % ("True" if msb else "False"),
             "CompressedData = %s" % ("True" if compressed_size is not None else "False")]
    if compressed_size is not None:
        lines.append("CompressedDataSize = %d" % compressed_size)
    if nd == 4:
        tm = [1.0 if r == c else 0.0 for c in range(4) for r in range(4)]
        for a in range(3):
            for r in range(3):
                tm[a * 4 + r] = g.dirs[a][r]
        lines += ["TransformMatrix = " + " ".join(fmt(x) for x in tm),
                  "Offset = " + " ".join(fmt(x) for x in list(g.origin) + [0.0]),
                  "CenterOfRotation = 0 0 0 0",
                  "ElementSpacing = " + " ".join(fmt(x) for x in list(g.spacing) + [2.0])]
    else:
        lines += ["TransformMatrix = " + " ".join(fmt(x) for x in dirs),
                  "Offset = " + " ".join(fmt(x) for x in g.origin), "CenterOfRotation = 0 0 0",
                  "AnatomicalOrientation = RAI",
                  "ElementSpacing = " + " ".join(fmt(x) for x in g.spacing)]
    lines.append("DimSize = " + " ".join(str(d) for d in phantom.dims))
    if phantom.dtype == "rgb8":
        lines.append("ElementNumberOfChannels = 3")
    lines += ["ElementType = " + MET_TYPE[phantom.dtype], "ElementDataFile = " + data_file]
    return ("\n".join(lines) + "\n").encode("ascii")


def metaimage_cases() -> None:
    ct_geo = oriented(CT_GEOM)
    data = stored_bytes("int16", CT.values)
    add_volume("v11-metaimage-ct-mha", "MetaImage", {"metaimage/v11-ct.mha": metaimage_header(CT, CT_GEOM, "LOCAL") + data}, CT,
               ["single-file MetaImage (.mha, ElementDataFile = LOCAL): text header then raw data",
                "TransformMatrix holds the direction of each axis in turn (LPS), Offset is the first voxel centre"],
               geometry=ct_geo)
    add_volume("v12-metaimage-ct-mhd-raw", "MetaImage (.mhd/.raw)",
               {"metaimage/v12-ct.mhd": metaimage_header(CT, CT_GEOM, "v12-ct.raw"), "metaimage/v12-ct.raw": data}, CT,
               ["detached MetaImage: .mhd header naming a .raw file in the same folder"], geometry=ct_geo)
    raw = stored_bytes("float32", FMRI.values)
    z = zlib_bytes(raw)
    add_volume("v13-metaimage-fmri-compressed", "MetaImage", {"metaimage/v13-fmri-4d.mha": metaimage_header(FMRI, FMRI_GEOM, "LOCAL", compressed_size=len(z)) + z},
               FMRI, ["4-D MetaImage, MET_FLOAT", "CompressedData = True: a zlib stream (RFC 1950) with CompressedDataSize"],
               geometry=oriented(FMRI_GEOM, time_spacing=2.0))
    add_volume("v14-metaimage-rgb", "MetaImage", {"metaimage/v14-rgb.mha": metaimage_header(RGB, FLAT_GEOM, "LOCAL") + stored_bytes("rgb8", RGB.values)},
               RGB, ["ElementNumberOfChannels = 3: interleaved RGB, MET_UCHAR"], geometry=oriented(FLAT_GEOM))
    add_volume("v15-metaimage-ct-msb", "MetaImage", {"metaimage/v15-ct-big-endian.mha": metaimage_header(CT, CT_GEOM, "LOCAL", msb=True) + stored_bytes("int16", CT.values, False)},
               CT, ["BinaryDataByteOrderMSB = True: big-endian voxels"], geometry=ct_geo, endian="big")


# ---------------------------------------------------------------- NRRD (teem, format version 4/5)

NRRD_TYPE = {"int16": "short", "uint8": "uchar", "float32": "float", "rgb8": "uchar"}


def nrrd_vec(v) -> str:
    return "(" + ",".join(fmt(x) for x in v) + ")"


def nrrd_header(phantom: Phantom, g: Optional[Geometry], encoding: str, *, endian: str = "little",
                data_file: Optional[str] = None) -> bytes:
    lines = ["NRRD0004", "# Complete NRRD file format specification at:",
             "# http://teem.sourceforge.net/nrrd/format.html",
             "type: " + NRRD_TYPE[phantom.dtype]]
    if phantom.dtype == "rgb8":
        lines += ["dimension: 3", "sizes: 3 %d %d" % phantom.dims[:2], "kinds: RGB-color domain domain",
                  "spacings: NaN %s %s" % (fmt(g.spacing[0]), fmt(g.spacing[1]))]
    else:
        nd = len(phantom.dims)
        dirs = [nrrd_vec([g.dirs[a][r] * g.spacing[a] for r in range(3)]) for a in range(3)]
        lines += ["dimension: %d" % nd, "space: left-posterior-superior",
                  "sizes: " + " ".join(str(d) for d in phantom.dims),
                  "space directions: " + " ".join(dirs + (["none"] if nd == 4 else [])),
                  "kinds: domain domain domain" + (" list" if nd == 4 else ""),
                  "space units: \"mm\" \"mm\" \"mm\"",
                  "space origin: " + nrrd_vec(g.origin)]
    if phantom.dtype != "uint8" or encoding == "ascii":
        pass
    if encoding != "ascii" and phantom.dtype not in ("uint8", "rgb8"):
        lines.append("endian: " + endian)
    lines.append("encoding: " + encoding)
    if data_file:
        lines.append("data file: " + data_file)
    return ("\n".join(lines) + "\n\n" if not data_file else "\n".join(lines) + "\n").encode("ascii")


def nrrd_cases() -> None:
    ct_geo = oriented(CT_GEOM)
    data = stored_bytes("int16", CT.values)
    add_volume("v16-nrrd-ct-raw", "NRRD", {"nrrd/v16-ct.nrrd": nrrd_header(CT, CT_GEOM, "raw") + data}, CT,
               ["attached NRRD, encoding raw: header, blank line, data",
                "space left-posterior-superior, oblique space directions (one vector per axis, spacing folded in)"],
               geometry=ct_geo)
    add_volume("v17-nrrd-ct-gzip", "NRRD", {"nrrd/v17-ct-gzip.nrrd": nrrd_header(CT, CT_GEOM, "gzip") + gzip_bytes(data)}, CT,
               ["encoding gzip: the data after the header is a gzip member"], geometry=ct_geo)
    add_volume("v18-nrrd-ct-detached", "NRRD (.nhdr/.raw)",
               {"nrrd/v18-ct.nhdr": nrrd_header(CT, CT_GEOM, "raw", data_file="v18-ct.raw"), "nrrd/v18-ct.raw": data}, CT,
               ["detached header (.nhdr) with 'data file:' naming a raw file relative to the header"], geometry=ct_geo)
    text = "\n".join(" ".join(str(v) for v in LABEL.values[r * NX:(r + 1) * NX]) for r in range(NY * NZ)) + "\n"
    add_volume("v19-nrrd-label-ascii", "NRRD", {"nrrd/v19-label-ascii.nrrd": nrrd_header(LABEL, CT_GEOM, "ascii") + text.encode("ascii")}, LABEL,
               ["encoding ascii: whitespace-separated numbers, one image row per line, no endian field"], geometry=ct_geo)
    add_volume("v20-nrrd-fmri-big-endian", "NRRD",
               {"nrrd/v20-fmri-4d-big-endian.nrrd": nrrd_header(FMRI, FMRI_GEOM, "raw", endian="big") + stored_bytes("float32", FMRI.values, False)},
               FMRI, ["4-D float, endian big; the fourth axis has kind list and space direction none"],
               geometry=oriented(FMRI_GEOM), endian="big")
    add_volume("v21-nrrd-rgb", "NRRD", {"nrrd/v21-rgb.nrrd": nrrd_header(RGB, FLAT_GEOM, "raw") + stored_bytes("rgb8", RGB.values)}, RGB,
               ["colour as a fastest axis of size 3 with kind RGB-color; no space field, per-axis spacings with NaN for the colour axis"],
               geometry={"spacing": [0.25, 0.25], "orientation": None})


# ---------------------------------------------------------------- FreeSurfer MGH / MGZ

def mgh(phantom: Phantom, g: Geometry) -> bytes:
    ras = g.ras()
    rot = ras_rotation(g)
    centre = [phantom.dims[a] / 2.0 for a in range(3)]
    c_ras = [ras[r][3] + sum(ras[r][a] * centre[a] for a in range(3)) for r in range(3)]
    mdc = [rot[r][a] for a in range(3) for r in range(3)]
    hdr = struct.pack(">7ih3f9f3f", 1, phantom.dims[0], phantom.dims[1], phantom.dims[2], 1, 4, 0, 1,
                      *g.spacing, *mdc, *c_ras)
    hdr += b"\0" * (284 - len(hdr))
    tail = struct.pack(">4f", 0.0, 0.0, 0.0, 0.0)          # TR, flip angle, TE, TI
    return hdr + stored_bytes("int16", phantom.values, False) + tail


def mgh_cases() -> None:
    data = mgh(CT, CT_GEOM)
    add_volume("v22-mgh-ct", "MGH", {"mgh/v22-ct.mgh": data}, CT,
               ["FreeSurfer MGH: big-endian, 284-byte header, type 4 (short), goodRASFlag 1",
                "orientation as Mdc direction cosines plus c_ras, the RAS of the volume centre (voxel dims/2), stored as float32",
                "optional tail with TR, flip angle, TE and TI after the data"],
               geometry=oriented(CT_GEOM, tolerance=1e-5), endian="big")
    add_volume("v23-mgz-ct", "MGZ", {"mgh/v23-ct.mgz": gzip_bytes(data)}, CT,
               ["MGZ: the same bytes gzip-compressed"], geometry=oriented(CT_GEOM, tolerance=1e-5), endian="big")


# ================================================================ main

def main() -> None:
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    series_ = [ct_series()]
    mr_cases()
    ct_slice_cases()
    colour_cases()
    multiframe_cases()
    special_cases()
    charset_cases()
    nifti_cases()
    metaimage_cases()
    nrrd_cases()
    mgh_cases()
    DICOM_CASES.sort(key=lambda e: e["id"])
    files = dict(DICOM_FILES)
    files.update(VOLUME_FILES)
    for rel in sorted(files):
        p = os.path.join(OUT, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(files[rel])
    third = json.load(open(os.path.join(THIRD, "sources.json"), encoding="utf-8"))
    manifest = {
        "corpus": "imaging-edge (synthetic DICOM, NIfTI, Analyze, MetaImage, NRRD and MGH files from formula phantoms, plus collected public samples)",
        "dicom_file_count": len(DICOM_CASES), "dicom_series_count": len(series_),
        "volume_case_count": len(VOLUME_CASES), "formats_file_count": len(files),
        "third_party_file_count": len(third["files"]),
        "phantoms": [{"name": p.name, "dims": list(p.dims), "dtype": p.dtype, "about": p.about,
                      "sha256": sha(p.canonical())} for p in PHANTOMS],
        "canonical_bytes": "voxel values little-endian, x fastest then y, z, t (DICOM: column fastest, then row, then frame); "
                           "rgb8/ybr8 three bytes per pixel interleaved; bit = one byte 0/1 per pixel",
        "dicom_series": series_, "dicom": DICOM_CASES, "volumes": VOLUME_CASES,
        "third_party": third,
    }
    with open(os.path.join(ROOT, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"Built {len(DICOM_CASES)} DICOM files, 1 DICOM series ({NZ} files + DICOMDIR) and "
          f"{len(VOLUME_CASES)} volume cases ({len(files)} files) into {OUT}")


if __name__ == "__main__":
    main()
