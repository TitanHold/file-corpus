#!/usr/bin/env python3
"""
verify_corpus.py: read every file of the ui-edge corpus back with readers written here from the
specifications, sharing no code with build_corpus.py, and compare what they find with manifest.json.

Usage:  python3 verify_corpus.py     (Python 3.12+, standard library only; prints ALL OK)

Readers: PNG (every chunk's CRC, unfiltering, Adam7, palettes and tRNS, text chunks) and APNG
(frame control, sequence numbers, compositing), ICO with BMP and PNG entries, SVG (ElementTree) and
SVGZ, WebP (RIFF, VP8X, and a VP8L decoder for the subset used: prefix codes, no transforms), the
Chromium DataPack v4 and v5, TrueType (table checksums, checkSumAdjustment, glyph outlines, composite
glyphs, cmap formats 4 and 12, metrics, names) and WOFF 1.0. Pixels are compared with the formulas in
source/make_sources.py, recomputed here.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import struct
import sys
import xml.etree.ElementTree as ET
import zlib
from typing import Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = json.load(open(os.path.join(HERE, "source", "spec.json"), encoding="utf-8"))
SPEC["items_by_id"] = {it["id"]: it for it in SPEC["items"]}
FAILS: List[str] = []


class Bad(Exception):
    pass


def check(cond: object, what: str) -> None:
    if not cond:
        raise Bad(what)


def read(rel: str) -> bytes:
    with open(os.path.join(HERE, "formats", rel), "rb") as f:
        return f.read()


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# ================================================================ the pixel formulas, again

def expected_rgba(name: str) -> bytes:
    im = SPEC["images"][name]
    f, w, h = im["formula"], im["w"], im["h"]
    out = bytearray()
    for y in range(h):
        for x in range(w):
            if f in ("badge", "icon8"):
                r = w // 2 - 1
                cx, cy = 2 * x + 1 - w, 2 * y + 1 - h
                d2 = cx * cx + cy * cy
                if d2 <= 4 * r * r:
                    a = 255
                elif d2 <= 4 * (r + 1) * (r + 1) and f == "badge":
                    a = 128
                else:
                    a = 0
                if a == 0:
                    out += bytes(4)
                elif f == "badge":
                    out += bytes((255 * x // (w - 1), 255 * y // (h - 1), 96 + 64 * ((x // 4 + y // 4) % 2), a))
                else:
                    out += bytes(SPEC["palette8"][1 + (x // 4 + 3 * (y // 4)) % 15] + [a])
            elif f == "stripes":
                i = (x // 3 + y // 2) % 16
                ta = SPEC["palette_alpha"]
                out += bytes(SPEC["palette"][i] + [ta[i] if i < len(ta) else 255])
            elif f == "ramp16":
                v = (x * 4099 + y * 257 * 13) % 65536
                out += bytes((v >> 8, v >> 8, v >> 8, 255))
            elif f == "rgbmix":
                out += bytes(((x * 37 + y * 11) % 256, (x * 7 + y * 53) % 256, (x * y * 5) % 256, 255))
            elif f == "gray_a":
                g = (x * 25 + y) % 256
                out += bytes((g, g, g, 255 - (y * 25) % 256))
            elif f == "checker":
                out += bytes((255,) * 4 if (x + y) % 2 == 0 else (0,) * 4)
    return bytes(out)


def check_image(rgba: bytes, w: int, h: int, it: Dict, what: str = "pixels") -> None:
    im = SPEC["images"][it["image"]]
    check((w, h) == (im["w"], im["h"]) == (it["width"], it["height"]), f"{what}: size")
    check(rgba == expected_rgba(it["image"]), f"{what}: differ from the formula")
    check(sha(rgba) == it["rgba8_sha256"], f"{what}: manifest hash")


# ================================================================ PNG

def png_chunks(d: bytes) -> List[Tuple[str, bytes]]:
    check(d[:8] == b"\x89PNG\r\n\x1a\n", "PNG signature")
    p, out = 8, []
    while p < len(d):
        n = struct.unpack_from(">I", d, p)[0]
        typ = d[p + 4:p + 8]
        body = d[p + 8:p + 8 + n]
        check(len(body) == n and n < 2 ** 31, "chunk length")
        check(struct.unpack_from(">I", d, p + 8 + n)[0] == zlib.crc32(typ + body), f"{typ!r}: CRC")
        out.append((typ.decode("ascii"), body))
        p += 12 + n
        if typ == b"IEND":
            break
    check(p == len(d) and out[-1] == ("IEND", b""), "IEND last, nothing after it")
    return out


def unfilter(data: bytes, w: int, h: int, bits_pp: int, interlace: bool) -> Tuple[List[List[int]], List[int]]:
    """Return the samples per pixel row by row (as row-major lists of pixel byte groups) and the filters seen."""
    bpp = max(1, bits_pp // 8)
    passes = [(0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)] \
        if interlace else [(0, 0, 1, 1)]
    grid: List[Optional[bytes]] = [None] * (w * h)
    p, used = 0, []
    for x0, y0, dx, dy in passes:
        pw, ph = len(range(x0, w, dx)), len(range(y0, h, dy))
        if pw == 0 or ph == 0:
            continue
        stride = (pw * bits_pp + 7) // 8
        prev = bytearray(stride)
        for r in range(ph):
            ft = data[p]
            check(ft <= 4, "filter type")
            used.append(ft)
            line = bytearray(data[p + 1:p + 1 + stride])
            check(len(line) == stride, "scanline length")
            p += 1 + stride
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                if ft == 1:
                    line[i] = (line[i] + a) & 0xFF
                elif ft == 2:
                    line[i] = (line[i] + b) & 0xFF
                elif ft == 3:
                    line[i] = (line[i] + (a + b) // 2) & 0xFF
                elif ft == 4:
                    pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                    line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 0xFF
            prev = line
            y = y0 + r * dy
            for k in range(pw):
                x = x0 + k * dx
                if bits_pp >= 8:
                    grid[y * w + x] = bytes(line[k * bpp:(k + 1) * bpp])
                else:
                    bit = k * bits_pp
                    v = (line[bit // 8] >> (8 - bits_pp - bit % 8)) & ((1 << bits_pp) - 1)
                    grid[y * w + x] = bytes([v])
    check(p == len(data), "extra bytes after the last scanline")
    check(all(g is not None for g in grid), "every pixel set")
    return grid, used  # type: ignore[return-value]


def png_decode(d: bytes, it: Optional[Dict] = None) -> Tuple[int, int, bytes, Dict]:
    ch = png_chunks(d)
    check(ch[0][0] == "IHDR" and len(ch[0][1]) == 13, "IHDR first")
    w, h, depth, ctype, comp, filt, inter = struct.unpack(">IIBBBBB", ch[0][1])
    check(comp == 0 and filt == 0 and inter in (0, 1), "IHDR methods")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    names = [c for c, _ in ch]
    plte = next((b for c, b in ch if c == "PLTE"), None)
    trns = next((b for c, b in ch if c == "tRNS"), b"")
    idat = [k for k, c in enumerate(names) if c == "IDAT"]
    check(idat == list(range(idat[0], idat[-1] + 1)), "IDAT chunks consecutive")
    raw = zlib.decompress(b"".join(ch[k][1] for k in idat))
    grid, used = unfilter(raw, w, h, depth * channels, bool(inter))
    rgba = bytearray()
    samples16 = bytearray()
    for g in grid:
        if ctype == 3:
            i = g[0]
            check(plte is not None and 3 * i < len(plte), "palette index")
            rgba += plte[3 * i:3 * i + 3] + bytes([trns[i] if i < len(trns) else 255])
        elif ctype == 6:
            rgba += g
        elif ctype == 2:
            rgba += g + b"\xff"
        elif ctype == 4:
            rgba += bytes((g[0], g[0], g[0], g[1]))
        else:
            samples16 += g
            rgba += bytes((g[0],) * 3 + (255,))
    info = {"chunks": names, "color_type": ctype, "bit_depth": depth, "interlace": bool(inter),
            "filters_used": sorted(set(used)), "chunk_bodies": ch, "gray16": bytes(samples16)}
    return w, h, bytes(rgba), info


def verify_png(it: Dict) -> None:
    d = read(it["file"])
    w, h, rgba, info = png_decode(d)
    check_image(rgba, w, h, it)
    check(info["chunks"] == it["chunks"], f"chunks {info['chunks']}")
    check((info["color_type"], info["bit_depth"], info["interlace"]) == (it["color_type"], it["bit_depth"], it["interlace"]),
          "IHDR")
    check(info["filters_used"] == it["filters_used"], "filters")
    if "gray16_be_sha256" in it:
        check(sha(info["gray16"]) == it["gray16_be_sha256"], "16-bit samples")
        exp = b"".join(struct.pack(">H", (x * 4099 + y * 257 * 13) % 65536) for y in range(h) for x in range(w))
        check(info["gray16"] == exp, "16-bit samples against the formula")
    texts = []
    for c, b in info["chunk_bodies"]:
        if c == "tEXt":
            k, v = b.split(b"\0", 1)
            texts.append({"chunk": c, "keyword": k.decode("latin-1"), "text": v.decode("latin-1")})
        elif c == "zTXt":
            k, rest = b.split(b"\0", 1)
            check(rest[0] == 0, "zTXt method")
            texts.append({"chunk": c, "keyword": k.decode("latin-1"), "text": zlib.decompress(rest[1:]).decode("latin-1")})
        elif c == "iTXt":
            k, rest = b.split(b"\0", 1)
            flag, method = rest[0], rest[1]
            lang, rest = rest[2:].split(b"\0", 1)
            tr, text = rest.split(b"\0", 1)
            check(method == 0, "iTXt method")
            text = zlib.decompress(text) if flag else text
            texts.append({"chunk": c, "keyword": k.decode("latin-1"), "text": text.decode("utf-8"),
                          "language": lang.decode("ascii"), "translated": tr.decode("utf-8")})
        elif c == "tIME":
            check(struct.unpack(">HBBBBB", b) == (2026, 1, 2, 3, 4, 6), "tIME")
        elif c == "pHYs":
            check(struct.unpack(">IIB", b) == (2835, 2835, 1), "pHYs")
        elif c == "gAMA":
            check(struct.unpack(">I", b)[0] == 45455, "gAMA")
        elif c == "sBIT":
            check(b == b"\x0c", "sBIT")
    check(texts == it["text"], "text chunks")
    if "apng" in it:
        verify_apng(it, info["chunk_bodies"], w, h, rgba)


def verify_apng(it: Dict, ch: List[Tuple[str, bytes]], w: int, h: int, first: bytes) -> None:
    a = it["apng"]
    actl = [b for c, b in ch if c == "acTL"]
    check(len(actl) == 1 and struct.unpack(">II", actl[0]) == (a["frames"], a["plays"]), "acTL")
    names = [c for c, _ in ch]
    check(names.index("acTL") < names.index("IDAT"), "acTL before IDAT")
    seq_expected = 0
    frames = []
    cur: Optional[Dict] = None
    for c, b in ch:
        if c == "fcTL":
            seq, fw, fh, fx, fy, dn, dd, dispose, blend = struct.unpack(">IIIIIHHBB", b)
            check(seq == seq_expected, "fcTL sequence number")
            seq_expected += 1
            cur = {"x": fx, "y": fy, "width": fw, "height": fh, "delay": [dn, dd], "dispose": dispose, "blend": blend,
                   "data": bytearray()}
            check(fx + fw <= w and fy + fh <= h, "frame inside the canvas")
            frames.append(cur)
        elif c == "IDAT" and cur is not None and len(frames) == 1:
            cur["data"] += b
        elif c == "fdAT":
            check(struct.unpack(">I", b[:4])[0] == seq_expected, "fdAT sequence number")
            seq_expected += 1
            cur["data"] += b[4:]
    check(len(frames) == a["frames"], "frame count")
    f1, f2 = frames
    check({k: f1[k] for k in a["frame1"]} == a["frame1"], "frame 1 control")
    check({k: f2[k] for k in a["frame2"] if k != "rgba8_sha256"} == {k: v for k, v in a["frame2"].items()
                                                                     if k != "rgba8_sha256"}, "frame 2 control")
    raw = zlib.decompress(bytes(f2["data"]))
    grid, _ = unfilter(raw, f2["width"], f2["height"], 32, False)
    sub = b"".join(grid)
    check(sha(sub) == a["frame2"]["rgba8_sha256"] and sub == expected_rgba(SPEC["items_by_id"][it["id"]]["apng"]["frame2"]["image"]),
          "frame 2 pixels")
    canvas = bytearray(first)  # frame 1 had dispose NONE, so frame 2 is drawn over it
    for y in range(f2["height"]):
        for x in range(f2["width"]):
            s = sub[4 * (y * f2["width"] + x):4 * (y * f2["width"] + x) + 4]
            o = 4 * ((f2["y"] + y) * w + f2["x"] + x)
            if f2["blend"] == 0:
                canvas[o:o + 4] = s
            else:
                sa = s[3]
                check(sa in (0, 255), "OVER with partial alpha not expected")
                if sa == 255:
                    canvas[o:o + 4] = s
    check(sha(bytes(canvas)) == a["canvas_after_frame2_rgba8_sha256"], "canvas after frame 2")


# ================================================================ ICO and BMP

def verify_ico(it: Dict) -> None:
    d = read(it["file"])
    res, typ, n = struct.unpack_from("<HHH", d)
    check(res == 0 and typ == 1 and n == len(it["entries"]), "ICONDIR")
    end = 6 + 16 * n
    for k, e in enumerate(it["entries"]):
        bw, bh, colors, r0, planes, bits, size, off = struct.unpack_from("<BBBBHHII", d, 6 + 16 * k)
        w, h = bw or 256, bh or 256
        check((w, h, bits, size, off) == (e["width"], e["height"], e["bit_count"], e["bytes"], e["offset"])
              and planes == 1 and r0 == 0 and colors == 0, "directory entry")
        check(off == end, "images packed in order")
        end = off + size
        blob = d[off:off + size]
        check(sha(blob) == e["sha256"], "entry bytes")
        if blob[:8] == b"\x89PNG\r\n\x1a\n":
            check(e["encoding"] == "png", "PNG entry")
            pw, ph, rgba, _ = png_decode(blob)
            check_image(rgba, pw, ph, e, f"entry {k}")
            continue
        hs, bw2, bh2, pl, bc, compr, isz = struct.unpack_from("<IiiHHII", blob)
        check(hs == 40 and bw2 == w and bh2 == 2 * h and pl == 1 and bc == bits and compr == 0, "BITMAPINFOHEADER")
        p = 40
        pal = []
        if bits == 8:
            pal = [blob[p + 4 * i:p + 4 * i + 3][::-1] for i in range(256)]
            p += 1024
        stride = (w * bits + 31) // 32 * 4
        mstride = (w + 31) // 32 * 4
        check(isz == stride * h + mstride * h and len(blob) == p + isz, "image size")
        xor, mask = blob[p:p + stride * h], blob[p + stride * h:]
        rgba = bytearray()
        for y in range(h):
            row = xor[(h - 1 - y) * stride:(h - y) * stride]
            mrow = mask[(h - 1 - y) * mstride:(h - y) * mstride]
            for x in range(w):
                transparent = mrow[x // 8] >> (7 - x % 8) & 1
                if bits == 32:
                    b_, g_, r_, a_ = row[4 * x:4 * x + 4]
                    check(transparent == (a_ == 0), "AND mask matches alpha")
                    rgba += bytes((r_, g_, b_, a_))
                else:
                    c = pal[row[x]]
                    rgba += bytes(4) if transparent else c + b"\xff"
                    if transparent:
                        check(row[x] == 0, "transparent pixels use index 0")
            check(not any(row[w * bits // 8:]), "row padding is zero")
        check_image(bytes(rgba), w, h, e, f"entry {k}")
    check(end == len(d), "nothing after the last image")


# ================================================================ SVG and SVGZ

SVG_NS = "{http://www.w3.org/2000/svg}"


def verify_svg(it: Dict, data: Optional[bytes] = None) -> None:
    d = read(it["file"]) if data is None else data
    check(d.startswith(b'<?xml version="1.0" encoding="UTF-8"?>\n') and b"\r" not in d, "XML declaration, LF")
    check(d.decode("utf-8") == SPEC["items_by_id"]["v01-svg-icon"]["svg"], "text as specified")
    root = ET.fromstring(d)
    check(root.tag == SVG_NS + "svg" and root.get("viewBox") == it["viewBox"] and root.get("width") == it["width"]
          and root.get("height") == it["height"], "root element")
    ids = [e.get("id") for e in root.iter() if e.get("id")]
    check(ids == it["ids"], "ids")
    uses = root.findall(f".//{SVG_NS}use")
    check(len(uses) == it["uses"], "use elements")
    for u in uses:
        ref = u.get("href") or u.get("{http://www.w3.org/1999/xlink}href")
        check(ref == "#tooth", "use target")
    check(root.find(f"{SVG_NS}title").text.startswith("TitaniumOS"), "title")
    check("歯車" in root.find(f"{SVG_NS}desc").text, "non-ASCII desc")
    text = root.find(f"{SVG_NS}text")
    check(text.text == "Ti  ⚙" and text.get("{http://www.w3.org/XML/1998/namespace}space") == "preserve", "xml:space text")
    style = root.find(f"{SVG_NS}defs/{SVG_NS}style").text
    check("@media (prefers-color-scheme: dark)" in style, "CSS in CDATA")


def verify_svgz(it: Dict, by: Dict[str, Dict]) -> None:
    d = read(it["file"])
    check(d[:4] == b"\x1f\x8b\x08\x08" and d[4:8] == b"\0\0\0\0", "gzip header with FNAME and mtime 0")
    name_end = d.index(b"\0", 10)
    check(d[10:name_end].decode() == it["gzip_name"], "gzip file name")
    inner = gzip.decompress(d)
    check(inner == read(by[it["gzip_of"]]["file"]), "content is v01")
    verify_svg(by[it["gzip_of"]], inner)


# ================================================================ WebP and VP8L

class Bits:
    def __init__(self, d: bytes) -> None:
        self.v = int.from_bytes(d, "little")
        self.n = len(d) * 8
        self.p = 0

    def read(self, n: int) -> int:
        check(self.p + n <= self.n, "VP8L: read past the end")
        r = (self.v >> self.p) & ((1 << n) - 1)
        self.p += n
        return r


class Huff:
    """A canonical prefix code read bit by bit, as VP8L and deflate store them."""

    def __init__(self, lengths: List[int], single: Optional[int] = None) -> None:
        self.single = single
        if single is not None:
            return
        used = [(l, s) for s, l in enumerate(lengths) if l]
        if len(used) == 1:
            self.single = used[0][1]
            return
        check(sum(2 ** -l for l, _ in used) == 1, "prefix code is complete")
        self.max = max(l for l, _ in used)
        self.table = {}
        bl_count = [0] * (self.max + 1)
        for l, _ in used:
            bl_count[l] += 1
        nxt, c = [0] * (self.max + 2), 0
        for b in range(1, self.max + 1):
            c = (c + bl_count[b - 1]) << 1
            nxt[b] = c
        for s, l in enumerate(lengths):
            if l:
                self.table[(l, nxt[l])] = s
                nxt[l] += 1

    def sym(self, bits: Bits) -> int:
        if self.single is not None:
            return self.single
        code = 0
        for l in range(1, self.max + 1):
            code = (code << 1) | bits.read(1)
            if (l, code) in self.table:
                return self.table[(l, code)]
        raise Bad("VP8L: invalid code")


ORDER = [17, 18, 0, 1, 2, 3, 4, 5, 16, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]


def read_code(b: Bits, alphabet: int) -> Huff:
    if b.read(1):  # simple
        n = b.read(1) + 1
        first8 = b.read(1)
        syms = [b.read(8 if first8 else 1)]
        if n == 2:
            syms.append(b.read(8))
        lengths = [0] * alphabet
        for s in syms:
            lengths[s] = 1
        if n == 1:
            return Huff([], single=syms[0])  # one symbol: zero bits per use
        return Huff(lengths)
    ncl = b.read(4) + 4
    cl = [0] * 19
    for k in range(ncl):
        cl[ORDER[k]] = b.read(3)
    clh = Huff(cl)
    if b.read(1):
        nbits = 2 + 2 * b.read(3)
        max_sym = 2 + b.read(nbits)
    else:
        max_sym = alphabet
    lengths, prev = [], 8
    while len(lengths) < alphabet and max_sym > 0:
        max_sym -= 1
        s = clh.sym(b)
        if s < 16:
            lengths.append(s)
            if s:
                prev = s
        elif s == 16:
            lengths += [prev] * (3 + b.read(2))
        elif s == 17:
            lengths += [0] * (3 + b.read(3))
        else:
            lengths += [0] * (11 + b.read(7))
    check(len(lengths) <= alphabet, "code lengths past the alphabet")
    return Huff(lengths + [0] * (alphabet - len(lengths)))


def vp8l_decode(d: bytes) -> Tuple[int, int, bytes]:
    check(d[0] == 0x2F, "VP8L signature")
    b = Bits(d[1:])
    w, h, alpha, ver = b.read(14) + 1, b.read(14) + 1, b.read(1), b.read(3)
    check(ver == 0, "VP8L version")
    check(b.read(1) == 0, "transforms are not in the subset this reader handles")
    check(b.read(1) == 0, "colour cache not in the subset")
    check(b.read(1) == 0, "meta prefix codes not in the subset")
    g, r, bl, a, dist = read_code(b, 280), read_code(b, 256), read_code(b, 256), read_code(b, 256), read_code(b, 40)
    out = bytearray()
    for _ in range(w * h):
        gs = g.sym(b)
        check(gs < 256, "backward references not in the subset")
        out += bytes((r.sym(b), gs, bl.sym(b), a.sym(b)))
    check(len(d) - 1 - (b.p + 7) // 8 < 1, "bytes after the image data")
    return w, h, bytes(out)


def verify_webp(it: Dict) -> None:
    d = read(it["file"])
    check(d[:4] == b"RIFF" and d[8:12] == b"WEBP" and struct.unpack_from("<I", d, 4)[0] == len(d) - 8, "RIFF header")
    p, chunks, bodies = 12, [], {}
    while p < len(d):
        tag, n = d[p:p + 4].decode("ascii"), struct.unpack_from("<I", d, p + 4)[0]
        bodies[tag] = d[p + 8:p + 8 + n]
        chunks.append(tag)
        if n % 2:
            check(d[p + 8 + n] == 0, "pad byte is zero")
        p += 8 + n + n % 2
    check(p == len(d) and chunks == it["chunks"], "chunks")
    w, h, rgba = vp8l_decode(bodies["VP8L"])
    check(len(bodies["VP8L"]) == it["vp8l_bytes"], "VP8L size")
    check_image(rgba, w, h, it)
    if "VP8X" in bodies:
        x = bodies["VP8X"]
        flags = x[0]
        names = [n for bit, n in ((0x10, "ALPHA"), (0x08, "EXIF"), (0x04, "XMP")) if flags & bit]
        check(names == it["vp8x_flags"] and not flags & 0xC3 and not any(x[1:4]), "VP8X flags")
        check(int.from_bytes(x[4:7], "little") + 1 == w and int.from_bytes(x[7:10], "little") + 1 == h, "canvas size")
        check(sha(bodies["EXIF"]) == it["exif_sha256"] and bodies["EXIF"][:4] == b"II*\0", "EXIF")
        check(sha(bodies["XMP "]) == it["xmp_sha256"] and ET.fromstring(bodies["XMP "].split(b"?>", 1)[1].rsplit(b"<?", 1)[0])
              is not None, "XMP")


# ================================================================ Chromium DataPack

def verify_pak(it: Dict) -> None:
    d = read(it["file"])
    ver = struct.unpack_from("<I", d)[0]
    check(ver == it["version"], "version")
    want = {r["id"]: r for r in it["resources"]}
    if ver == 5:
        enc, n, na = struct.unpack_from("<IHH", d, 4)
        ents = [struct.unpack_from("<HI", d, 12 + 6 * k) for k in range(n + 1)]
        aliases = [struct.unpack_from("<HH", d, 12 + 6 * (n + 1) + 4 * k) for k in range(na)]
        check(ents[0][1] == 12 + 6 * (n + 1) + 4 * na, "data starts after the tables")
        check(ents[-1] == (0, len(d)), "sentinel entry")
        got = {}
        for k in range(n):
            got[ents[k][0]] = d[ents[k][1]:ents[k + 1][1]]
        check([e[0] for e in ents[:-1]] == sorted(e[0] for e in ents[:-1]), "ids sorted")
        al = [{"id": a, "target": ents[i][0]} for a, i in aliases]
        check(al == it["aliases"], "aliases")
        for a in al:
            got[a["id"]] = got[a["target"]]
    else:
        n, enc = struct.unpack_from("<IB", d, 4)
        ents = [struct.unpack_from("<HI", d, 9 + 6 * k) for k in range(n + 1)]
        check(ents[0][1] == 9 + 6 * (n + 1) and ents[-1] == (0, len(d)), "v4 tables")
        got = {ents[k][0]: d[ents[k][1]:ents[k + 1][1]] for k in range(n)}
        for a in it["duplicated_aliases"]:
            check(got[a["id"]] == got[a["copy_of"]], "alias copy")
    check(enc == 1, "encoding UTF-8")
    for rid, r in want.items():
        b = got[rid]
        check(len(b) == r["bytes"] and sha(b) == r["sha256"], f"resource {rid}")
        if r["kind"] == "gzip":
            check(b[:2] == b"\x1f\x8b" and sha(gzip.decompress(b)) == r["inflated_sha256"], f"resource {rid}: gzip")
        if r["kind"] == "png":
            png_decode(b)
        if r["kind"] == "json":
            json.loads(b.decode("utf-8"))


# ================================================================ TrueType and WOFF

def u32sum(b: bytes) -> int:
    b = b + b"\0" * (-len(b) % 4)
    return sum(int.from_bytes(b[k:k + 4], "big") for k in range(0, len(b), 4)) & 0xFFFFFFFF


def sfnt_tables(d: bytes) -> Tuple[Dict[str, bytes], Dict[str, Tuple[int, int, int]]]:
    ver, n, sr, es, rs = struct.unpack_from(">IHHHH", d)
    check(ver == 0x00010000, "TrueType outlines")
    check(sr == 16 * 2 ** (n.bit_length() - 1) and es == n.bit_length() - 1 and rs == 16 * n - sr, "binary search fields")
    tabs, recs = {}, {}
    tags = []
    for k in range(n):
        tag, cs, off, ln = struct.unpack_from(">4sIII", d, 12 + 16 * k)
        t = tag.decode("latin-1")
        tags.append(tag)
        check(off % 4 == 0 and off + ln <= len(d), f"{t}: offset")
        tabs[t] = d[off:off + ln]
        recs[t] = (cs, off, ln)
        body = bytearray(tabs[t])
        if t == "head":
            body[8:12] = bytes(4)
        check(u32sum(bytes(body)) == cs, f"{t}: checksum")
        check(not any(d[off + ln:off + ln + (-ln % 4)]), f"{t}: zero padding")
    check(tags == sorted(tags), "table records sorted by tag")
    return tabs, recs


def decode_glyph(glyf: bytes, loca: List[int], gid: int) -> Dict:
    g = glyf[loca[gid]:loca[gid + 1]]
    if not g:
        return {"contours": [], "bbox": [0, 0, 0, 0]}
    nc, *bbox = struct.unpack_from(">hhhhh", g)
    if nc < 0:
        comps, p = [], 10
        while True:
            fl, idx = struct.unpack_from(">HH", g, p)
            p += 4
            check(fl & 0x0002, "ARGS_ARE_XY_VALUES")
            if fl & 0x0001:
                dx, dy = struct.unpack_from(">hh", g, p)
                p += 4
            else:
                dx, dy = struct.unpack_from(">bb", g, p)
                p += 2
            check(not fl & (0x0008 | 0x0040 | 0x0080 | 0x0100), "no scale, no instructions")
            comps.append([idx, dx, dy])
            if not fl & 0x0020:
                break
        return {"components": comps, "bbox": bbox}
    ends = list(struct.unpack_from(f">{nc}H", g, 10))
    p = 10 + 2 * nc
    ilen = struct.unpack_from(">H", g, p)[0]
    p += 2 + ilen
    npts = ends[-1] + 1
    flags = []
    while len(flags) < npts:
        f = g[p]
        p += 1
        flags.append(f)
        if f & 0x08:
            flags += [f] * g[p]
            p += 1
    check(len(flags) == npts, "flag count")
    coords = []
    for short, same in ((0x02, 0x10), (0x04, 0x20)):
        v, vals = 0, []
        for f in flags:
            if f & short:
                d = g[p]
                p += 1
                v += d if f & same else -d
            elif not f & same:
                v += struct.unpack_from(">h", g, p)[0]
                p += 2
            vals.append(v)
        coords.append(vals)
    check(len(g) - p < 4, "glyph data length")
    pts = [[x, y, f & 1] for x, y, f in zip(coords[0], coords[1], flags)]
    contours, s = [], 0
    for e in ends:
        contours.append(pts[s:e + 1])
        s = e + 1
    xs, ys = coords
    check(bbox == [min(xs), min(ys), max(xs), max(ys)], "glyph bounding box")
    return {"contours": contours, "bbox": bbox}


def cmap_lookup(cmap: bytes) -> Tuple[Dict[int, int], Dict[int, int]]:
    ver, n = struct.unpack_from(">HH", cmap)
    subs = {}
    for k in range(n):
        p, e, off = struct.unpack_from(">HHI", cmap, 4 + 8 * k)
        subs[(p, e)] = off
    off = subs[(3, 1)]
    fmt, ln, lang, segx2 = struct.unpack_from(">HHHH", cmap, off)
    check(fmt == 4, "format 4")
    sc = segx2 // 2
    q = off + 14
    ends = struct.unpack_from(f">{sc}H", cmap, q)
    starts = struct.unpack_from(f">{sc}H", cmap, q + segx2 + 2)
    deltas = struct.unpack_from(f">{sc}h", cmap, q + 2 * segx2 + 2)
    ros = struct.unpack_from(f">{sc}H", cmap, q + 3 * segx2 + 2)
    check(ends[-1] == 0xFFFF and struct.unpack_from(">H", cmap, q + segx2)[0] == 0, "format 4 end segment and pad")
    f4 = {}
    for s, e, dl, ro in zip(starts, ends, deltas, ros):
        check(ro == 0, "idDelta segments only")
        for c in range(s, e + 1):
            if c != 0xFFFF:
                f4[c] = (c + dl) % 65536
    off = subs[(3, 10)]
    fmt, _, ln, lang, ng = struct.unpack_from(">HHIII", cmap, off)
    check(fmt == 12 and ln == 16 + 12 * ng, "format 12")
    f12 = {}
    for k in range(ng):
        s, e, g0 = struct.unpack_from(">III", cmap, off + 16 + 12 * k)
        for c in range(s, e + 1):
            f12[c] = g0 + c - s
    return f4, f12


def verify_font_tables(it: Dict, tabs: Dict[str, bytes]) -> None:
    head = tabs["head"]
    (ver, rev, adj, magic, flags, upem) = struct.unpack_from(">IIIIHH", head)
    check(magic == 0x5F0F3CF5 and upem == it["units_per_em"], "head")
    xmin, ymin, xmax, ymax = struct.unpack_from(">hhhh", head, 36)
    check([xmin, ymin, xmax, ymax] == it["font_bbox"], "font bounding box")
    loc_fmt = struct.unpack_from(">h", head, 50)[0]
    maxp = tabs["maxp"]
    ng = struct.unpack_from(">H", maxp, 4)[0]
    check(ng == it["num_glyphs"] and struct.unpack_from(">I", maxp)[0] == 0x00010000 and len(maxp) == 32, "maxp")
    loca = list(struct.unpack(f">{ng + 1}{'H' if loc_fmt == 0 else 'I'}", tabs["loca"]))
    if loc_fmt == 0:
        loca = [2 * x for x in loca]
    check(loca == sorted(loca) and loca[-1] == len(tabs["glyf"]), "loca")
    glyphs = it["glyphs"]
    order = it["glyph_order"]
    pts_max = cont_max = 0
    for k, g in enumerate(glyphs):
        dec = decode_glyph(tabs["glyf"], loca, k)
        check(dec["bbox"] == it["bboxes"][k], f"{g['name']}: bbox")
        if "components" in g:
            check(dec["components"] == [[order.index(c), dx, dy] for c, dx, dy in g["components"]], f"{g['name']}: components")
        else:
            check(dec["contours"] == g["contours"], f"{g['name']}: outline")
            pts_max = max(pts_max, sum(len(c) for c in g["contours"]))
            cont_max = max(cont_max, len(g["contours"]))
    check(struct.unpack_from(">HH", maxp, 6) == (pts_max, cont_max), "maxp points and contours")
    hhea = tabs["hhea"]
    nh = struct.unpack_from(">H", hhea, 34)[0]
    check(nh == ng, "numberOfHMetrics")
    adv = [struct.unpack_from(">Hh", tabs["hmtx"], 4 * k) for k in range(ng)]
    check([a for a, _ in adv] == it["advances"], "advance widths")
    check(all(l == it["bboxes"][k][0] for k, (_, l) in enumerate(adv)), "left side bearings equal xMin")
    check(struct.unpack_from(">H", hhea, 10)[0] == max(it["advances"]), "advanceWidthMax")
    f4, f12 = cmap_lookup(tabs["cmap"])
    want = {int(k[2:], 16): order.index(v) for k, v in it["cmap"].items()}
    check(f12 == want and f4 == {c: g for c, g in want.items() if c <= 0xFFFF}, "cmap formats 4 and 12")
    name = tabs["name"]
    fmt, count, so = struct.unpack_from(">HHH", name)
    names = {}
    keys = []
    for k in range(count):
        p, e, lang, nid, ln, off = struct.unpack_from(">HHHHHH", name, 6 + 12 * k)
        keys.append((p, e, lang, nid))
        raw = name[so + off:so + off + ln]
        if p == 3:
            names[str(nid)] = raw.decode("utf-16-be")
        else:
            check(raw.decode("mac_roman") == it["family"], "Macintosh family name")
    check(keys == sorted(keys), "name records sorted")
    check(names == it["names"], "names")
    check(struct.unpack_from(">I", tabs["post"])[0] == 0x00030000 and len(tabs["post"]) == 32, "post 3.0")
    os2 = tabs["OS/2"]
    check(struct.unpack_from(">H", os2)[0] == 4 and len(os2) == 96, "OS/2 version 4")
    r1, r2, r3, r4 = struct.unpack_from(">IIII", os2, 42)
    check(r1 & 3 == 3 and r2 & (1 << 25), "Unicode ranges: Basic Latin, Latin-1, non-BMP")
    check(struct.unpack_from(">HH", os2, 64) == (0x20, 0xFFFF), "first and last character index")


def verify_ttf(it: Dict) -> None:
    d = read(it["file"])
    tabs, recs = sfnt_tables(d)
    check(list(tabs) == sorted(it["tables"], key=str.encode), "tables")
    for t, (cs, off, ln) in recs.items():
        check(it["tables"][t] == {"offset": off, "length": ln, "checksum": cs}, f"{t}: record")
    check((0xB1B0AFBA - u32sum(d)) & 0xFFFFFFFF == 0, "whole-font checksum (checkSumAdjustment)")
    check(struct.unpack_from(">I", tabs["head"], 8)[0] == it["check_sum_adjustment"], "checkSumAdjustment")
    verify_font_tables(it, tabs)


def verify_woff(it: Dict, by: Dict[str, Dict]) -> None:
    d = read(it["file"])
    (sig, flavor, length, n, res, total, major, minor, moff, mlen, morig, poff, plen) = struct.unpack_from(">4sIIHHIHHIIIII", d)
    check(sig == b"wOFF" and flavor == 0x00010000 and length == len(d) and res == 0 and [major, minor] == it["version"],
          "WOFF header")
    ttf_it = by[it["of"]]
    tabs: Dict[str, bytes] = {}
    infos, prev_end = [], 44 + 20 * n
    for k in range(n):
        tag, off, comp, orig, cs = struct.unpack_from(">4sIIII", d, 44 + 20 * k)
        t = tag.decode("latin-1")
        check(off % 4 == 0 and off >= prev_end and comp <= orig, f"{t}: placement")
        prev_end = off + comp
        raw = d[off:off + comp]
        data = raw if comp == orig else zlib.decompress(raw)
        check(len(data) == orig, f"{t}: length")
        body = bytearray(data)
        if t == "head":
            body[8:12] = bytes(4)
        check(u32sum(bytes(body)) == cs == ttf_it["tables"][t]["checksum"], f"{t}: original checksum")
        tabs[t] = data
        infos.append({"tag": t, "stored": comp == orig, "comp_length": comp, "orig_length": orig})
    check(infos == it["tables"], "table directory")
    check(total == 12 + 16 * n + sum(len(v) + (-len(v) % 4) for v in tabs.values()) == it["total_sfnt_size"],
          "totalSfntSize")
    check(moff % 4 == 0 and moff >= prev_end, "metadata placement")
    meta = zlib.decompress(d[moff:moff + mlen])
    check(len(meta) == morig and sha(meta) == it["metadata_sha256"], "metadata")
    check(ET.fromstring(meta).tag == "metadata", "metadata XML")
    check(poff % 4 == 0 and poff >= moff + mlen and poff + plen == len(d), "private block placement")
    check(sha(d[poff:poff + plen]) == it["private_sha256"], "private block")
    ttf = read(ttf_it["file"])
    ttabs, _ = sfnt_tables(ttf)
    check(tabs == ttabs, "tables equal the TrueType font's")
    verify_font_tables(ttf_it, tabs)


# ================================================================ main

def main() -> None:
    manifest = json.load(open(os.path.join(HERE, "manifest.json"), encoding="utf-8"))
    by = {it["id"]: it for it in manifest["items"]}
    listed = set()
    for it in manifest["items"]:
        listed.add(it["file"])
        try:
            data = read(it["file"])
            check(len(data) == it["bytes"] and sha(data) == it["sha256"], "file hash")
            k = it["kind"]
            if k == "png":
                verify_png(it)
            elif k == "ico":
                verify_ico(it)
            elif k == "svg":
                verify_svg(it)
            elif k == "svgz":
                verify_svgz(it, by)
            elif k == "webp":
                verify_webp(it)
            elif k == "pak":
                verify_pak(it)
            elif k == "ttf":
                verify_ttf(it)
            elif k == "woff":
                verify_woff(it, by)
            else:
                raise Bad(f"unknown kind {k}")
            print(f"OK   {k:<5} {it['id']}")
        except Exception as e:  # noqa: BLE001
            FAILS.append(it["id"])
            print(f"BAD  {it['kind']:<5} {it['id']}: {type(e).__name__}: {e}")
    on_disk = set()
    for root, _, files in os.walk(os.path.join(HERE, "formats")):
        for f in files:
            on_disk.add(os.path.relpath(os.path.join(root, f), os.path.join(HERE, "formats")).replace(os.sep, "/"))
    if on_disk != listed:
        FAILS.append("files")
        print(f"BAD  files not in the manifest or missing: {sorted(on_disk ^ listed)}")
    if FAILS:
        print(f"{len(FAILS)} FAILED")
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
