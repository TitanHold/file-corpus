#!/usr/bin/env python3
"""
build_corpus.py: write the ui-edge corpus (PNG, APNG, ICO, SVG/SVGZ, WebP lossless, Chromium .pak
resource packs, a TrueType font and its WOFF) from source/spec.json, and write manifest.json.

Usage:  python3 build_corpus.py      (Python 3.12+, standard library only)

Nothing here runs an image library or font tool. Every file is written from its specification: PNG
(ISO/IEC 15948 and the PNG 3rd edition for APNG), ICO/BMP (Microsoft's icon and DIB formats), SVG
(written as text), WebP (RFC 9649: RIFF container and the VP8L lossless bitstream), Chromium's
DataPack (ui/base/resource/data_pack.cc), TrueType (OpenType 1.9 tables) and WOFF 1.0 (W3C). Deflate
is this script's own (fixed Huffman codes, LZ77), so no zlib build changes the bytes.
"""

from __future__ import annotations

import binascii
import hashlib
import json
import os
import shutil
import struct
from typing import Dict, List, Tuple

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "formats")
SPEC = json.load(open(os.path.join(ROOT, "source", "spec.json"), encoding="utf-8"))
T0 = SPEC["t0"]


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def write(rel: str, data: bytes) -> None:
    path = os.path.join(OUT, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def crc32(b: bytes) -> int:
    return binascii.crc32(b) & 0xFFFFFFFF


# ================================================================ deflate (RFC 1951), zlib (RFC 1950), gzip (RFC 1952)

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


def gzip_stream(data: bytes, name: str = "") -> bytes:
    flags = 0x08 if name else 0
    hdr = b"\x1f\x8b\x08" + bytes([flags]) + struct.pack("<I", 0) + b"\x00\x03"
    if name:
        hdr += name.encode("latin-1") + b"\0"
    return hdr + deflate(data, window=32768) + struct.pack("<II", crc32(data), len(data) & 0xFFFFFFFF)


# ================================================================ pixels

def in_circle(x: int, y: int, w: int, h: int, r: int) -> int:
    """Twice the coordinates, so the centre of an even-sized image falls between pixels."""
    dx, dy = 2 * x + 1 - w, 2 * y + 1 - h
    return dx * dx + dy * dy - 4 * r * r


def pixels(name: str) -> Tuple[int, int, List[Tuple[int, ...]]]:
    im = SPEC["images"][name]
    f, w, h = im["formula"], im["w"], im["h"]
    out: List[Tuple[int, ...]] = []
    for y in range(h):
        for x in range(w):
            if f in ("badge", "icon8"):
                r = w // 2 - 1
                d = in_circle(x, y, w, h, r)
                ring = in_circle(x, y, w, h, r + 1)
                a = 255 if d <= 0 else (128 if ring <= 0 and f == "badge" else 0)
                if f == "badge":
                    px = (255 * x // (w - 1), 255 * y // (h - 1), 96 + 64 * ((x // 4 + y // 4) % 2), a)
                else:
                    c = SPEC["palette8"][1 + (x // 4 + 3 * (y // 4)) % 15]
                    px = (c[0], c[1], c[2], a)
                out.append(px if a else (0, 0, 0, 0))
            elif f == "stripes":
                out.append(((x // 3 + y // 2) % 16,))
            elif f == "ramp16":
                out.append(((x * 4099 + y * 257 * 13) % 65536,))
            elif f == "rgbmix":
                out.append(((x * 37 + y * 11) % 256, (x * 7 + y * 53) % 256, (x * y * 5) % 256))
            elif f == "gray_a":
                out.append(((x * 25 + y) % 256, 255 - (y * 25) % 256))
            elif f == "checker":
                out.append((255, 255, 255, 255) if (x + y) % 2 == 0 else (0, 0, 0, 0))
            else:
                raise ValueError(f)
    return w, h, out


def to_rgba(name: str, px: List[Tuple[int, ...]]) -> bytes:
    f = SPEC["images"][name]["formula"]
    if f == "stripes":
        pal, ta = SPEC["palette"], SPEC["palette_alpha"]
        return b"".join(bytes(pal[i] + [ta[i] if i < len(ta) else 255]) for (i,) in px)
    if f == "rgbmix":
        return b"".join(bytes(p + (255,)) for p in px)
    if f == "gray_a":
        return b"".join(bytes((g, g, g, a)) for g, a in px)
    if f == "ramp16":
        return b"".join(bytes((v >> 8,) * 3 + (255,)) for (v,) in px)
    return b"".join(bytes(p) for p in px)


def image_truth(name: str) -> Dict:
    w, h, px = pixels(name)
    d = {"image": name, "width": w, "height": h, "rgba8_sha256": sha256(to_rgba(name, px))}
    if SPEC["images"][name]["formula"] == "ramp16":
        d["gray16_be_sha256"] = sha256(b"".join(struct.pack(">H", v) for (v,) in px))
    return d


# ================================================================ PNG and APNG

PNG_SIG = b"\x89PNG\r\n\x1a\n"
COLOR = {"gray16": (0, 16, 2), "rgb8": (2, 8, 3), "palette4": (3, 4, 1), "graya8": (4, 8, 2), "rgba8": (6, 8, 4)}
ADAM7 = [(0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)]


def chunk(typ: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + typ + data + struct.pack(">I", crc32(typ + data))


def row_bytes(color: str, row: List[Tuple[int, ...]]) -> bytes:
    if color == "palette4":
        idx = [p[0] for p in row] + ([0] if len(row) % 2 else [])
        return bytes((idx[k] << 4) | idx[k + 1] for k in range(0, len(idx), 2))
    if color == "gray16":
        return b"".join(struct.pack(">H", p[0]) for p in row)
    return b"".join(bytes(p) for p in row)


def paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else (b if pb <= pc else c)


def filter_rows(rows: List[bytes], bpp: int, filters: List[int]) -> bytes:
    out = bytearray()
    prev = bytes(len(rows[0])) if rows else b""
    for row, ft in zip(rows, filters):
        f = bytearray()
        for i, x in enumerate(row):
            a = row[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            pred = (0, a, b, (a + b) // 2, paeth(a, b, c))[ft]
            f.append((x - pred) & 0xFF)
        out += bytes([ft]) + f
        prev = row
    return bytes(out)


def png_scanlines(w: int, h: int, px: List[Tuple[int, ...]], color: str, cycle: bool, interlace: bool) -> Tuple[bytes, List[int]]:
    bpp = max(1, COLOR[color][1] * COLOR[color][2] // 8)
    used: List[int] = []
    passes = ADAM7 if interlace else [(0, 0, 1, 1)]
    out = bytearray()
    for x0, y0, dx, dy in passes:
        cols = list(range(x0, w, dx))
        rows = [row_bytes(color, [px[y * w + x] for x in cols]) for y in range(y0, h, dy)]
        if not cols or not rows:
            continue
        fl = [(k % 5 if cycle else 0) for k in range(len(rows))]
        used += fl
        out += filter_rows(rows, bpp, fl)
    return bytes(out), used


def build_png(item: Dict) -> Tuple[bytes, Dict]:
    w, h, px = pixels(item["image"])
    ctype, depth, _ = COLOR[item["color"]]
    interlace = item.get("interlace", False)
    raw, used = png_scanlines(w, h, px, item["color"], item.get("filters") == "cycle", interlace)
    z = zlib_stream(raw)
    out = bytearray(PNG_SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, depth, ctype, 0, 0, 1 if interlace else 0)))
    chunks = ["IHDR"]

    def add(typ: str, data: bytes) -> None:
        out.extend(chunk(typ.encode(), data))
        chunks.append(typ)

    if item["id"].startswith("g01"):
        add("gAMA", struct.pack(">I", 45455))
        add("sRGB", b"\x00")
        add("pHYs", struct.pack(">IIB", 2835, 2835, 1))
        import datetime
        d = datetime.datetime.fromtimestamp(T0, datetime.timezone.utc)
        add("tIME", struct.pack(">HBBBBB", d.year, d.month, d.day, d.hour, d.minute, d.second))
    if item["color"] == "gray16":
        add("sBIT", b"\x0c")
    if item["color"] == "palette4":
        add("PLTE", b"".join(bytes(c) for c in SPEC["palette"]))
        add("tRNS", bytes(SPEC["palette_alpha"]))
    texts = []
    for t in item.get("text", []):
        if t[0] == "tEXt":
            add("tEXt", t[1].encode("latin-1") + b"\0" + t[2].encode("latin-1"))
        elif t[0] == "zTXt":
            add("zTXt", t[1].encode("latin-1") + b"\0\0" + zlib_stream(t[2].encode("latin-1")))
        else:
            body = t[2].encode("utf-8")
            add("iTXt", t[1].encode("latin-1") + b"\0" + bytes([1 if t[5] else 0, 0]) + t[3].encode() + b"\0"
                + t[4].encode("utf-8") + b"\0" + (zlib_stream(body) if t[5] else body))
        texts.append({"chunk": t[0], "keyword": t[1], "text": t[2], **({"language": t[3], "translated": t[4]}
                                                                         if t[0] == "iTXt" else {})})
    det: Dict = {}
    ap = item.get("apng")
    if ap:
        f2 = ap["frame2"]
        w2, h2, px2 = pixels(f2["image"])
        add("acTL", struct.pack(">II", 2, ap["plays"]))
        add("fcTL", struct.pack(">IIIIIHHBB", 0, w, h, 0, 0, *ap["frame1_delay"], 0, 0))
        add("IDAT", z)
        raw2, _ = png_scanlines(w2, h2, px2, "rgba8", False, False)
        add("fcTL", struct.pack(">IIIIIHHBB", 1, w2, h2, f2["x"], f2["y"], *f2["delay"], f2["dispose"], f2["blend"]))
        add("fdAT", struct.pack(">I", 2) + zlib_stream(raw2))
        canvas = list(px)
        for y in range(h2):
            for x in range(w2):
                p = px2[y * w2 + x]
                if p[3] == 255:
                    canvas[(f2["y"] + y) * w + f2["x"] + x] = p
                else:
                    assert p[3] == 0
        det["apng"] = {"frames": 2, "plays": ap["plays"],
                       "frame1": {"x": 0, "y": 0, "width": w, "height": h, "delay": ap["frame1_delay"], "dispose": 0,
                                  "blend": 0},
                       "frame2": {"x": f2["x"], "y": f2["y"], "width": w2, "height": h2, "delay": f2["delay"],
                                  "dispose": f2["dispose"], "blend": f2["blend"],
                                  "rgba8_sha256": sha256(to_rgba(f2["image"], px2))},
                       "canvas_after_frame2_rgba8_sha256": sha256(b"".join(bytes(p) for p in canvas))}
    elif item.get("idat_split"):
        n = item["idat_split"]
        for k in range(0, len(z), n):
            add("IDAT", z[k:k + n])
    else:
        add("IDAT", z)
    add("IEND", b"")
    return bytes(out), {**image_truth(item["image"]), "color_type": ctype, "bit_depth": depth, "interlace": interlace,
                        "filters_used": sorted(set(used)), "chunks": chunks, "text": texts, **det}


# ================================================================ ICO and BMP

def bmp_entry(name: str, encoding: str) -> bytes:
    w, h, px = pixels(name)
    and_stride = ((w + 31) // 32) * 4
    mask = bytearray()
    for y in reversed(range(h)):
        row = bytearray(and_stride)
        for x in range(w):
            if px[y * w + x][3] == 0:
                row[x // 8] |= 0x80 >> (x % 8)
        mask += row
    if encoding == "bmp32":
        xor = b"".join(bytes((p[2], p[1], p[0], p[3])) for y in reversed(range(h)) for p in px[y * w:(y + 1) * w])
        pal = b""
        bits = 32
    else:
        pal8 = SPEC["palette8"]
        index = {tuple(c): k for k, c in enumerate(pal8)}
        stride = (w + 3) // 4 * 4
        xor = b"".join(bytes(index[p[:3]] for p in px[y * w:(y + 1) * w]).ljust(stride, b"\0") for y in reversed(range(h)))
        pal = b"".join(bytes((c[2], c[1], c[0], 0)) for c in pal8) + bytes(4 * (256 - len(pal8)))
        bits = 8
    hdr = struct.pack("<IiiHHIIiiII", 40, w, 2 * h, 1, bits, 0, len(xor) + len(mask), 0, 0, 0, 0)
    return hdr + pal + xor + bytes(mask)


def build_ico(item: Dict) -> Tuple[bytes, Dict]:
    blobs, entries = [], []
    for e in item["entries"]:
        w, h, _ = pixels(e["image"])
        if e["encoding"] == "png":
            blob, _ = build_png({"id": "ico-png", "image": e["image"], "color": "rgba8"})
            bits = 32
        else:
            blob = bmp_entry(e["image"], e["encoding"])
            bits = 32 if e["encoding"] == "bmp32" else 8
        blobs.append(blob)
        entries.append({**image_truth(e["image"]), "encoding": e["encoding"], "bit_count": bits, "bytes": len(blob),
                        "sha256": sha256(blob)})
    off = 6 + 16 * len(blobs)
    out = bytearray(struct.pack("<HHH", 0, 1, len(blobs)))
    for e, blob in zip(entries, blobs):
        out += struct.pack("<BBBBHHII", e["width"] % 256, e["height"] % 256, 0, 0, 1, e["bit_count"], len(blob), off)
        e["offset"] = off
        off += len(blob)
    for b in blobs:
        out += b
    return bytes(out), {"entries": entries}


# ================================================================ WebP lossless (RFC 9649)

class BitWriter:
    def __init__(self) -> None:
        self.out, self.acc, self.n = bytearray(), 0, 0

    def put(self, v: int, n: int) -> None:
        self.acc |= v << self.n
        self.n += n
        while self.n >= 8:
            self.out.append(self.acc & 0xFF)
            self.acc >>= 8
            self.n -= 8

    def code(self, c: int, n: int) -> None:
        """A Huffman code, most significant bit first, into an LSB-first stream."""
        for k in reversed(range(n)):
            self.put((c >> k) & 1, 1)

    def done(self) -> bytes:
        if self.n:
            self.out.append(self.acc & 0xFF)
        return bytes(self.out)


CL_ORDER = [17, 18, 0, 1, 2, 3, 4, 5, 16, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]


def vp8l_flat_code(bw: BitWriter, alphabet: int) -> None:
    """A normal prefix code giving symbols 0-255 length 8 (and any others length 0), written as the
    tokens 8, then repeat-previous (16) codes; max_symbol stops before the unused symbols."""
    bw.put(0, 1)  # normal code
    n_cl = CL_ORDER.index(8) + 1
    bw.put(n_cl - 4, 4)
    for sym in CL_ORDER[:n_cl]:
        bw.put(1 if sym in (8, 16) else 0, 3)
    repeats = []
    left = 255
    while left:
        r = min(6, left) if left - min(6, left) == 0 or left - min(6, left) >= 3 else left - 3
        repeats.append(r)
        left -= r
    tokens = 1 + len(repeats)
    if alphabet > 256:
        bw.put(1, 1)  # max_symbol present
        nbits = 2
        while (1 << nbits) <= tokens - 2:
            nbits += 2
        bw.put((nbits - 2) // 2, 3)
        bw.put(tokens - 2, nbits)
    else:
        bw.put(0, 1)
    bw.code(0, 1)  # literal length 8 (canonical code 0)
    for r in repeats:
        bw.code(1, 1)  # 16: repeat previous
        bw.put(r - 3, 2)


def build_vp8l(name: str) -> bytes:
    w, h, px = pixels(name)
    bw = BitWriter()
    bw.put(0x2F, 8)
    bw.put(w - 1, 14)
    bw.put(h - 1, 14)
    bw.put(1, 1)  # alpha is used
    bw.put(0, 3)  # version
    bw.put(0, 1)  # no transform
    bw.put(0, 1)  # no colour cache
    bw.put(0, 1)  # no meta prefix codes
    vp8l_flat_code(bw, 256 + 24)  # green + length prefixes
    for _ in range(3):
        vp8l_flat_code(bw, 256)  # red, blue, alpha
    bw.put(1, 1)  # distance: simple code, one symbol, 1-bit symbol 0
    bw.put(0, 1)
    bw.put(0, 1)
    bw.put(0, 1)
    for r, g, b, a in px:
        bw.code(g, 8)
        bw.code(r, 8)
        bw.code(b, 8)
        bw.code(a, 8)
    return bw.done()


def riff_chunk(tag: bytes, data: bytes) -> bytes:
    return tag + struct.pack("<I", len(data)) + data + (b"\0" if len(data) % 2 else b"")


EXIF = (b"II*\x00\x08\x00\x00\x00\x01\x00" + struct.pack("<HHII", 0x0131, 2, 12, 26) + b"\x00\x00\x00\x00"
        + b"file-corpus\x00")
XMP = (b'<?xpacket begin="\xef\xbb\xbf" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta xmlns:x="adobe:ns:meta/">'
       b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description '
       b'xmlns:dc="http://purl.org/dc/elements/1.1/" dc:format="image/webp"/></rdf:RDF></x:xmpmeta>'
       b'<?xpacket end="r"?>')


def build_webp(item: Dict) -> Tuple[bytes, Dict]:
    w, h, _ = pixels(item["image"])
    vp8l = build_vp8l(item["image"])
    if item.get("extended"):
        vp8x = struct.pack("<B3x", 0x10 | 0x08 | 0x04) + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little")
        body = riff_chunk(b"VP8X", vp8x) + riff_chunk(b"VP8L", vp8l) + riff_chunk(b"EXIF", EXIF) + riff_chunk(b"XMP ", XMP)
        chunks = ["VP8X", "VP8L", "EXIF", "XMP "]
    else:
        body = riff_chunk(b"VP8L", vp8l)
        chunks = ["VP8L"]
    data = b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WEBP" + body
    det = {**image_truth(item["image"]), "chunks": chunks, "vp8l_bytes": len(vp8l)}
    if item.get("extended"):
        det.update(exif_sha256=sha256(EXIF), xmp_sha256=sha256(XMP), vp8x_flags=["ALPHA", "EXIF", "XMP"])
    return data, det


# ================================================================ Chromium DataPack (.pak)

def pak_resources(built: Dict[str, bytes]) -> List[Tuple[int, bytes, Dict]]:
    out = []
    for r in SPEC["pak_resources"]:
        if r["kind"] == "png":
            data = built[r["of"]]
        elif r["kind"] == "gzip":
            data = gzip_stream(r["text"].encode())
        else:
            data = r["text"].encode("utf-8")
        info = {"id": r["id"], "kind": r["kind"], "bytes": len(data), "sha256": sha256(data)}
        if r["kind"] == "gzip":
            info["inflated_sha256"] = sha256(r["text"].encode())
        out.append((r["id"], data, info))
    return out


def build_pak(item: Dict, built: Dict[str, bytes]) -> Tuple[bytes, Dict]:
    res = pak_resources(built)
    aliases = SPEC["pak_aliases"]
    if item["version"] == 5:
        hdr_len = 12 + 6 * (len(res) + 1) + 4 * len(aliases)
        out = bytearray(struct.pack("<IIHH", 5, 1, len(res), len(aliases)))
        off = hdr_len
        for rid, data, _ in res:
            out += struct.pack("<HI", rid, off)
            off += len(data)
        out += struct.pack("<HI", 0, off)
        ids = [r[0] for r in res]
        for alias, target in aliases:
            out += struct.pack("<HH", alias, ids.index(target))
        for _, data, _ in res:
            out += data
        return bytes(out), {"version": 5, "encoding": "UTF8", "resources": [r[2] for r in res],
                            "aliases": [{"id": a, "target": t} for a, t in aliases]}
    # version 4 has no alias table: the alias is written as its own copy of the target's bytes
    by_id = {rid: data for rid, data, _ in res}
    entries = sorted([(rid, data) for rid, data, _ in res] + [(a, by_id[t]) for a, t in aliases])
    out = bytearray(struct.pack("<IIB", 4, len(entries), 1))
    off = 9 + 6 * (len(entries) + 1)
    for rid, data in entries:
        out += struct.pack("<HI", rid, off)
        off += len(data)
    out += struct.pack("<HI", 0, off)
    for _, data in entries:
        out += data
    return bytes(out), {"version": 4, "encoding": "UTF8", "resources": [r[2] for r in res],
                        "duplicated_aliases": [{"id": a, "copy_of": t} for a, t in aliases]}


# ================================================================ TrueType (OpenType 1.9) and WOFF 1.0

def table_checksum(data: bytes) -> int:
    data = data + bytes(-len(data) % 4)
    return sum(struct.unpack(f">{len(data) // 4}I", data)) & 0xFFFFFFFF


def encode_simple_glyph(contours: List[List[List[int]]]) -> Tuple[bytes, Tuple[int, int, int, int], int]:
    pts = [p for c in contours for p in c]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    bbox = (min(xs), min(ys), max(xs), max(ys))
    ends, n = [], 0
    for c in contours:
        n += len(c)
        ends.append(n - 1)
    flags, xb, yb = [], bytearray(), bytearray()
    px = py = 0
    for x, y, on in pts:
        f = 1 if on else 0
        dx, dy = x - px, y - py
        for d, short, same, buf in ((dx, 0x02, 0x10, xb), (dy, 0x04, 0x20, yb)):
            if d == 0:
                f |= same
            elif -255 <= d <= 255:
                f |= short | (same if d > 0 else 0)
                buf.append(abs(d))
            else:
                buf += struct.pack(">h", d)
        flags.append(f)
        px, py = x, y
    fb = bytearray()
    k = 0
    while k < len(flags):  # runs of the same flag use REPEAT_FLAG
        run = 1
        while k + run < len(flags) and flags[k + run] == flags[k] and run < 256:
            run += 1
        if run > 2:
            fb += bytes([flags[k] | 0x08, run - 1])
        else:
            fb += bytes(flags[k:k + run])
        k += run
    data = (struct.pack(">hhhhh", len(contours), *bbox) + struct.pack(f">{len(ends)}H", *ends) + struct.pack(">H", 0)
            + bytes(fb) + bytes(xb) + bytes(yb))
    return data, bbox, len(pts)


def build_ttf(item: Dict) -> Tuple[bytes, Dict]:
    glyphs = SPEC["font_glyphs"]
    gid = {g["name"]: k for k, g in enumerate(glyphs)}
    gdata, bboxes, npts, ncont = [], [], [], []
    for g in glyphs:
        if "components" in g:
            boxes = [(bboxes[gid[c]][0] + dx, bboxes[gid[c]][1] + dy, bboxes[gid[c]][2] + dx, bboxes[gid[c]][3] + dy)
                     for c, dx, dy in g["components"]]
            bb = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
            body = bytearray(struct.pack(">hhhhh", -1, *bb))
            for k, (c, dx, dy) in enumerate(g["components"]):
                fl = 0x0002 | (0x0020 if k + 1 < len(g["components"]) else 0)  # ARGS_ARE_XY_VALUES, MORE_COMPONENTS
                if all(-128 <= v <= 127 for v in (dx, dy)):
                    body += struct.pack(">HHbb", fl, gid[c], dx, dy)
                else:
                    body += struct.pack(">HHhh", fl | 0x0001, gid[c], dx, dy)
            gdata.append(bytes(body))
            bboxes.append(bb)
            npts.append(sum(npts[gid[c]] for c, _, _ in g["components"]))
            ncont.append(sum(ncont[gid[c]] for c, _, _ in g["components"]))
        elif g["contours"]:
            data, bb, n = encode_simple_glyph(g["contours"])
            gdata.append(data)
            bboxes.append(bb)
            npts.append(n)
            ncont.append(len(g["contours"]))
        else:
            gdata.append(b"")
            bboxes.append((0, 0, 0, 0))
            npts.append(0)
            ncont.append(0)
    glyf, loca = bytearray(), []
    for d in gdata:
        loca.append(len(glyf))
        glyf += d + bytes(-len(d) % 4)
    loca.append(len(glyf))
    loca_b = struct.pack(f">{len(loca)}H", *[o // 2 for o in loca])
    real = [b for b, g in zip(bboxes, glyphs) if g.get("contours") or g.get("components")]
    fb = (min(b[0] for b in real), min(b[1] for b in real), max(b[2] for b in real), max(b[3] for b in real))
    advances = [g["advance"] for g in glyphs]
    lsbs = [b[0] for b in bboxes]
    hmtx = b"".join(struct.pack(">Hh", a, l) for a, l in zip(advances, lsbs))
    rsbs = [a - (b[2] - b[0]) - b[0] for a, b, g in zip(advances, bboxes, glyphs) if g.get("contours") or g.get("components")]
    hhea = struct.pack(">IhhhHhhhhhhhhhhhH", 0x00010000, 800, -200, 0, max(advances), min(lsbs[k] for k, g in enumerate(glyphs)
                       if g.get("contours") or g.get("components")), min(rsbs),
                       max(b[2] for b in real), 1, 0, 0, 0, 0, 0, 0, 0, len(glyphs))
    composite = [k for k, g in enumerate(glyphs) if "components" in g]
    maxp = struct.pack(">IHHHHHHHHHHHHHH", 0x00010000, len(glyphs),
                       max(n for k, n in enumerate(npts) if k not in composite),
                       max(n for k, n in enumerate(ncont) if k not in composite),
                       max(npts[k] for k in composite), max(ncont[k] for k in composite), 2, 0, 0, 0, 0, 0, 0,
                       max(len(glyphs[k]["components"]) for k in composite), 1)
    cmap_pairs = sorted((int(k, 16), gid[v]) for k, v in item["cmap"].items())
    bmp = [(c, g) for c, g in cmap_pairs if c <= 0xFFFF]
    segs = bmp + [(0xFFFF, 0)]
    segx2 = 2 * len(segs)
    es = (len(segs)).bit_length() - 1
    sr = 2 * (1 << es)
    f4 = struct.pack(">HHHH", segx2, sr, es, segx2 - sr)
    f4 += struct.pack(f">{len(segs)}H", *[c for c, _ in segs]) + b"\0\0"
    f4 += struct.pack(f">{len(segs)}H", *[c for c, _ in segs])
    f4 += struct.pack(f">{len(segs)}H", *[((g - c) % 65536) if c != 0xFFFF else 1 for c, g in segs])
    f4 += struct.pack(f">{len(segs)}H", *[0] * len(segs))
    sub4 = struct.pack(">HHH", 4, 6 + len(f4), 0) + f4
    sub12 = struct.pack(">HHIII", 12, 0, 16 + 12 * len(cmap_pairs), 0, len(cmap_pairs)) + b"".join(
        struct.pack(">III", c, c, g) for c, g in cmap_pairs)
    cmap = struct.pack(">HH", 0, 2) + struct.pack(">HHI", 3, 1, 20) + struct.pack(">HHI", 3, 10, 20 + len(sub4)) + sub4 + sub12
    names = {0: "Synthetic test font made for file-corpus (MIT). Not for real use.", 1: item["family"], 2: item["style"],
             3: f"file-corpus:{item['family']} {item['style']}:2026", 4: f"{item['family']} {item['style']}",
             5: item["version"], 6: (item["family"] + "-" + item["style"]).replace(" ", "")}
    recs = [(1, 0, 0, 1, item["family"].encode("mac_roman"))] + [(3, 1, 0x409, k, v.encode("utf-16-be"))
                                                                 for k, v in sorted(names.items())]
    strings, rec_b = bytearray(), bytearray()
    for p, e, lang, nid, s in recs:
        rec_b += struct.pack(">HHHHHH", p, e, lang, nid, len(s), len(strings))
        strings += s
    name = struct.pack(">HHH", 0, len(recs), 6 + 12 * len(recs)) + bytes(rec_b) + bytes(strings)
    post = struct.pack(">IIhhIIIII", 0x00030000, 0, -100, 50, 0, 0, 0, 0, 0)
    xavg = sum(advances) // len(advances)
    # OS/2: Basic Latin and Latin-1 Supplement (bits 0, 1) and bit 57 (characters outside the BMP)
    os2 = struct.pack(">HhHHHhhhhhhhhhhh10sIIII4sHHHhhhHHIIhhHHH", 4, xavg, 400, 5, 0, 650, 700, 0, 140, 650, 700, 0, 480,
                      50, 250, 0, bytes(10), 0b11, 1 << (57 - 32), 0, 0, b"NONE", 0x0040,
                      min(c for c, _ in cmap_pairs), 0xFFFF, 800, -200, 0, fb[3], -fb[1], 1, 0, 500, 700, 0, 32, 0)
    created = T0 + 2082844800
    head = struct.pack(">IIIIHHqqhhhhHHhhh", 0x00010000, 0x00010000, 0, 0x5F0F3CF5, 0x000B, 1000, created, created,
                       *fb, 0, 8, 2, 0, 0)
    tables = {"head": head, "hhea": hhea, "maxp": maxp, "OS/2": os2, "hmtx": hmtx, "cmap": cmap, "loca": loca_b,
              "glyf": bytes(glyf), "name": name, "post": post}
    order = ["head", "hhea", "maxp", "OS/2", "hmtx", "cmap", "loca", "glyf", "name", "post"]
    n = len(tables)
    es = n.bit_length() - 1
    sr = 16 * (1 << es)
    out = bytearray(struct.pack(">IHHHH", 0x00010000, n, sr, es, 16 * n - sr))
    offsets, off = {}, 12 + 16 * n
    for t in order:
        offsets[t] = off
        off += len(tables[t]) + (-len(tables[t]) % 4)
    for t in sorted(tables, key=str.encode):
        out += t.encode().ljust(4) + struct.pack(">III", table_checksum(tables[t]), offsets[t], len(tables[t]))
    for t in order:
        out += tables[t] + bytes(-len(tables[t]) % 4)
    adj = (0xB1B0AFBA - table_checksum(bytes(out))) & 0xFFFFFFFF
    out[offsets["head"] + 8:offsets["head"] + 12] = struct.pack(">I", adj)
    det = {"family": item["family"], "style": item["style"], "units_per_em": 1000, "num_glyphs": len(glyphs),
           "glyph_order": [g["name"] for g in glyphs], "cmap": {f"U+{c:04X}": glyphs[g]["name"] for c, g in cmap_pairs},
           "advances": advances, "bboxes": [list(b) for b in bboxes], "font_bbox": list(fb), "names": {str(k): v for k, v in names.items()},
           "tables": {t: {"offset": offsets[t], "length": len(tables[t]), "checksum": table_checksum(tables[t])}
                      for t in order},
           "check_sum_adjustment": adj, "glyphs": glyphs}
    return bytes(out), det


def build_woff(ttf: bytes) -> Tuple[bytes, Dict]:
    num = struct.unpack_from(">H", ttf, 4)[0]
    recs = []
    for k in range(num):
        tag, cs, off, ln = struct.unpack_from(">4sIII", ttf, 12 + 16 * k)
        data = ttf[off:off + ln]
        z = zlib_stream(data)
        stored = len(z) >= len(data)
        recs.append((tag, cs, data, data if stored else z))
    meta_xml = ('<?xml version="1.0" encoding="UTF-8"?>\n<metadata version="1.0">\n'
                '  <uniqueid id="file-corpus:Corpus Test Regular:2026"/>\n'
                '  <vendor name="file-corpus" url="https://github.com/adpaolucci/file-corpus"/>\n'
                '  <license url="https://opensource.org/license/mit"><text xml:lang="en">MIT</text></license>\n'
                '</metadata>\n').encode()
    meta = zlib_stream(meta_xml)
    priv = b"file-corpus private data block: arbitrary bytes \x00\x01\x02\xff"
    off = 44 + 20 * num
    dir_b, body = bytearray(), bytearray()
    table_info = []
    for tag, cs, data, comp in recs:
        dir_b += struct.pack(">4sIIII", tag, off + len(body), len(comp), len(data), cs)
        table_info.append({"tag": tag.decode(), "stored": comp is data, "comp_length": len(comp), "orig_length": len(data)})
        body += comp + bytes(-len(comp) % 4)
    meta_off = off + len(body)
    body += meta + bytes(-len(meta) % 4)
    priv_off = off + len(body)
    body += priv
    total_sfnt = 12 + 16 * num + sum(len(d) + (-len(d) % 4) for _, _, d, _ in recs)
    length = 44 + len(dir_b) + len(body)
    hdr = struct.pack(">4sIIHHIHHIIIII", b"wOFF", 0x00010000, length, num, 0, total_sfnt, 1, 0, meta_off, len(meta),
                      len(meta_xml), priv_off, len(priv))
    return hdr + bytes(dir_b) + bytes(body), {
        "flavor": "TrueType", "total_sfnt_size": total_sfnt, "tables": table_info, "metadata_sha256": sha256(meta_xml),
        "private_sha256": sha256(priv), "version": [1, 0]}


# ================================================================ main

def main() -> None:
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    items: List[Dict] = []
    built: Dict[str, bytes] = {}
    details: Dict[str, Dict] = {}
    for it in SPEC["items"]:
        k = it["kind"]
        if k == "png":
            data, det = build_png(it)
        elif k == "ico":
            data, det = build_ico(it)
        elif k == "svg":
            data = it["svg"].encode("utf-8")
            det = {"root": "svg", "width": "48", "height": "48", "viewBox": "0 0 24 24",
                   "ids": ["title", "g", "tooth"], "uses": 4, "line_ends": "LF"}
        elif k == "svgz":
            data = gzip_stream(built[it["of"]], name=os.path.basename(SPEC_ITEMS[it["of"]]["file"]))
            det = {"gzip_of": it["of"], "gzip_name": os.path.basename(SPEC_ITEMS[it["of"]]["file"]), "mtime": 0}
        elif k == "webp":
            data, det = build_webp(it)
        elif k == "pak":
            data, det = build_pak(it, built)
        elif k == "ttf":
            data, det = build_ttf(it)
        elif k == "woff":
            data, det = build_woff(built[it["of"]])
            det["of"] = it["of"]
        else:
            raise ValueError(k)
        built[it["id"]] = data
        details[it["id"]] = det
        write(it["file"], data)
        items.append({"id": it["id"], "kind": k, "file": it["file"], "covers": it["covers"], "bytes": len(data),
                      "sha256": sha256(data), **det})
    by_kind: Dict[str, int] = {}
    for it in items:
        by_kind[it["kind"]] = by_kind.get(it["kind"], 0) + 1
    manifest = {"corpus": "ui-edge (UI images, icons, resource packs, fonts; spec-built)", "item_count": len(items),
                "by_kind": dict(sorted(by_kind.items())), "items": items}
    with open(os.path.join(ROOT, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"wrote {len(items)} items")


SPEC_ITEMS = {it["id"]: it for it in SPEC["items"]}

if __name__ == "__main__":
    main()
