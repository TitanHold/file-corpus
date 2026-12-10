#!/usr/bin/env python3
"""
verify_corpus.py — Read every file of the imaging-edge corpus back with readers written here
from the format specifications and check what they recover against manifest.json. Prints one
OK/BAD line per group, then ALL OK, and exits non-zero on any mismatch. Standard library only
(Python 3.12 or later).

The readers share no code with build_corpus.py: a DICOM parser (implicit/explicit VR, both
byte orders, deflate, undefined lengths, VR UN sequences, encapsulation), RLE and lossless
JPEG decoders, a DICOMDIR walker, and header parsers for NIfTI-1/2, Analyze 7.5, MetaImage,
NRRD and MGH. Voxels are hashed in the canonical layout the manifest describes, and the
geometry each header implies is compared with the expected affine.

Third-party files are checked against third-party/sources.json: size and SHA-256 first, then
whatever structure these readers can confirm (header dimensions, magic numbers, DICOM
attributes, the JPEG 2000 SIZ marker).
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import struct
import sys
import zlib
from typing import Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.abspath(__file__))
F = os.path.join(ROOT, "formats")
MAN = json.load(open(os.path.join(ROOT, "manifest.json"), encoding="utf-8"))


def fpath(rel: str) -> str:
    return os.path.join(F, *rel.split("/"))


def read(rel: str) -> bytes:
    with open(fpath(rel), "rb") as f:
        return f.read()


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def diff(label: str, got, want) -> List[str]:
    return [] if got == want else [f"{label}: got {got!r}, expected {want!r}"]


def close(label: str, got: List[List[float]], want: List[List[float]], tol: float) -> List[str]:
    for r in range(len(want)):
        for c in range(len(want[r])):
            if not math.isclose(got[r][c], want[r][c], abs_tol=tol):
                return [f"{label}: got {[[round(x, 6) for x in row] for row in got]}, expected {want}"]
    return []


# ================================================================ DICOM

# VRs of the standard tags this reader must know for implicit VR files and VR UN elements.
VR_OF = {
    0x00080005: "CS", 0x00080008: "CS", 0x00080016: "UI", 0x00080018: "UI", 0x00080020: "DA", 0x00080060: "CS",
    0x00080070: "LO", 0x00080080: "LO", 0x00080090: "PN", 0x00081030: "LO", 0x0008103E: "LO",
    0x00081140: "SQ", 0x00081150: "UI", 0x00081155: "UI", 0x00100010: "PN", 0x00100020: "LO",
    0x00200013: "IS", 0x00200032: "DS", 0x00200037: "DS", 0x00204000: "LT", 0x00280002: "US", 0x00280004: "CS",
    0x00280006: "US", 0x00280008: "IS", 0x00280010: "US", 0x00280011: "US", 0x00280030: "DS", 0x00280100: "US",
    0x00280101: "US", 0x00280102: "US", 0x00280103: "US", 0x00281052: "DS", 0x00281053: "DS",
    0x7FE00010: "OW", 0x00290010: "LO",
}
KEYWORD = {
    "SpecificCharacterSet": 0x00080005, "SOPClassUID": 0x00080016, "SOPInstanceUID": 0x00080018,
    "AcquisitionDateTime": 0x0008002A, "Modality": 0x00080060, "LongCodeValue": 0x00080119,
    "RetrieveURL": 0x00081190, "StudyDescription": 0x00081030, "PatientName": 0x00100010,
    "PatientID": 0x00100020, "PatientAge": 0x00101010, "NumberOfFrames": 0x00280008,
    "PhotometricInterpretation": 0x00280004, "PlanarConfiguration": 0x00280006, "Rows": 0x00280010,
    "Columns": 0x00280011, "BitsAllocated": 0x00280100, "BitsStored": 0x00280101,
    "PixelRepresentation": 0x00280103, "RescaleIntercept": 0x00281052,
    "RedPaletteColorLookupTableDescriptor": 0x00281101, "SegmentationType": 0x00620001,
}
LONG = {b"OB", b"OD", b"OF", b"OL", b"OV", b"OW", b"SQ", b"SV", b"UC", b"UR", b"UT", b"UN", b"UV"}
UNDEF = 0xFFFFFFFF
ITEM, ITEM_END, SEQ_END = 0xFFFEE000, 0xFFFEE00D, 0xFFFEE0DD


class Elem:
    __slots__ = ("vr", "value", "items", "frags", "offset")

    def __init__(self, vr, value=b"", items=None, frags=None, offset=0):
        self.vr, self.value, self.items, self.frags, self.offset = vr, value, items, frags, offset


class Item(dict):
    offset = 0


class Reader:
    def __init__(self, buf: bytes, explicit: bool, little: bool) -> None:
        self.buf, self.explicit, self.little = buf, explicit, little

    def u16(self, p: int) -> int:
        return struct.unpack_from("<H" if self.little else ">H", self.buf, p)[0]

    def u32(self, p: int) -> int:
        return struct.unpack_from("<I" if self.little else ">I", self.buf, p)[0]

    def tag(self, p: int) -> int:
        return (self.u16(p) << 16) | self.u16(p + 2)

    def dataset(self, pos: int, end: int, stop_on_delim: bool = False) -> Tuple[Item, int]:
        ds = Item()
        while pos < end:
            tag = self.tag(pos)
            if tag == ITEM_END:
                if not stop_on_delim:
                    raise ValueError("unexpected item delimiter at %d" % pos)
                return ds, pos + 8
            if tag >> 16 == 0xFFFE:
                raise ValueError("unexpected delimiter %08X at %d" % (tag, pos))
            start = pos
            if self.explicit:
                vr = self.buf[pos + 4:pos + 6]
                if vr in LONG:
                    length, pos = self.u32(pos + 8), pos + 12
                else:
                    length, pos = self.u16(pos + 6), pos + 8
                vr = vr.decode("ascii")
            else:
                vr, length, pos = VR_OF.get(tag), self.u32(pos + 4), pos + 8
            if tag == 0x7FE00010 and length == UNDEF:
                frags, pos = self.fragments(pos)
                ds[tag] = Elem("OB", frags=frags, offset=start)
            elif vr == "UN" and length == UNDEF:
                # PS3.5 6.2.2: an undefined-length UN holds an Implicit VR Little Endian sequence
                sub = Reader(self.buf, False, True)
                items, pos = sub.sequence(pos, UNDEF)
                ds[tag] = Elem("UN-SQ", items=items, offset=start)
            elif vr == "SQ" or (vr is None and length == UNDEF):
                items, pos = self.sequence(pos, length)
                ds[tag] = Elem("SQ", items=items, offset=start)
            else:
                ds[tag] = Elem(vr, self.buf[pos:pos + length], offset=start)
                pos += length
        return ds, pos

    def sequence(self, pos: int, length: int) -> Tuple[List[Item], int]:
        end = len(self.buf) if length == UNDEF else pos + length
        items = []
        while pos < end:
            tag, ilen = self.tag(pos), self.u32(pos + 4)
            if tag == SEQ_END:
                return items, pos + 8
            if tag != ITEM:
                raise ValueError("expected item at %d, found %08X" % (pos, tag))
            start = pos
            if ilen == UNDEF:
                item, pos = self.dataset(pos + 8, len(self.buf), stop_on_delim=True)
            else:
                item, _ = self.dataset(pos + 8, pos + 8 + ilen)
                pos = pos + 8 + ilen
            item.offset = start
            items.append(item)
        if length == UNDEF:
            raise ValueError("sequence without delimiter")
        return items, pos

    def fragments(self, pos: int) -> Tuple[List[bytes], int]:
        frags = []
        while True:
            tag, ln = self.tag(pos), self.u32(pos + 4)
            if tag == SEQ_END:
                return frags, pos + 8
            if tag != ITEM:
                raise ValueError("bad fragment item at %d" % pos)
            frags.append(self.buf[pos + 8:pos + 8 + ln])
            pos += 8 + ln


class DicomFile:
    def __init__(self, data: bytes) -> None:
        self.preamble = data[128:132] == b"DICM"
        pos = 132 if self.preamble else 0
        self.meta = Item()
        meta_reader = Reader(data, True, True)
        # group 0002 is always explicit VR little endian; read element by element so a missing
        # group length doesn't matter
        while pos + 8 <= len(data) and struct.unpack_from("<H", data, pos)[0] == 0x0002:
            one, pos = meta_reader.dataset(pos, pos + 8 + self._meta_len(data, pos))
            self.meta.update(one)
        self.has_meta = bool(self.meta)
        if 0x00020010 in self.meta:
            self.ts = self.meta[0x00020010].value.rstrip(b"\0 ").decode()
        else:
            # no meta: guess from whether bytes 4-5 look like a VR
            self.ts = "1.2.840.10008.1.2.1" if data[pos + 4:pos + 6].isalpha() and data[pos + 4:pos + 6].isupper() else "1.2.840.10008.1.2"
        body = data[pos:]
        if self.ts == "1.2.840.10008.1.2.1.99":
            body = zlib.decompressobj(-15).decompress(body)
            pos = 0
            data = body
        else:
            body = data
        self.explicit = self.ts != "1.2.840.10008.1.2"
        self.little = self.ts != "1.2.840.10008.1.2.2"
        self.reader = Reader(data, self.explicit, self.little)
        self.ds, _ = self.reader.dataset(pos, len(data))

    @staticmethod
    def _meta_len(data: bytes, pos: int) -> int:
        vr = data[pos + 4:pos + 6]
        if vr in LONG:
            return 4 + struct.unpack_from("<I", data, pos + 8)[0]
        return struct.unpack_from("<H", data, pos + 6)[0]

    def charset(self) -> List[str]:
        e = self.ds.get(0x00080005)
        return [] if e is None else [v.strip() for v in e.value.decode("ascii").split("\\")]

    def text(self, tag: int, ds: Optional[Item] = None) -> Optional[str]:
        e = (ds or self.ds).get(tag)
        return None if e is None else decode_text(e.value, self.charset())

    def num(self, tag: int, ds: Optional[Item] = None) -> Optional[List]:
        e = (ds or self.ds).get(tag)
        return None if e is None else decode_value(e, self.little, self.charset(), tag)

    def int1(self, tag: int, default=None, ds: Optional[Item] = None):
        v = self.num(tag, ds)
        if v is None:
            return default
        v = v[0] if isinstance(v, list) else v
        return int(v)


def decode_text(raw: bytes, charsets: List[str]) -> str:
    cs = [c for c in charsets if c]
    if any("IR 87" in c or "IR 159" in c for c in cs):
        s = raw.decode("iso2022_jp")
    elif "ISO_IR 192" in cs:
        s = raw.decode("utf-8")
    elif "ISO_IR 100" in cs:
        s = raw.decode("latin-1")
    else:
        s = raw.decode("ascii")
    return s.rstrip(" \0")


NUMVR = {"US": "H", "SS": "h", "UL": "I", "SL": "i", "FL": "f", "FD": "d", "UV": "Q", "SV": "q",
         "OF": "f", "OD": "d", "OL": "I", "OV": "Q"}


def decode_value(e: Elem, little: bool, charsets: List[str], tag: int = 0):
    vr = e.vr
    if vr == "UN" and tag in VR_OF:
        vr = VR_OF[tag]
    if vr in NUMVR:
        n = struct.calcsize(NUMVR[vr])
        return list(struct.unpack(("<" if little else ">") + "%d%s" % (len(e.value) // n, NUMVR[vr]), e.value))
    if vr == "AT":
        vals = struct.unpack(("<" if little else ">") + "%dH" % (len(e.value) // 2), e.value)
        return ["%04X%04X" % (vals[i], vals[i + 1]) for i in range(0, len(vals), 2)]
    if vr in ("OB", "OW", "UN"):
        return e.value.hex()
    s = decode_text(e.value, charsets)
    if vr in ("LT", "ST", "UT", "UR"):
        return s
    parts = s.split("\\")
    return parts[0] if len(parts) == 1 else parts


def norm(v):
    if isinstance(v, list) and len(v) == 1:
        return norm(v[0])
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    if isinstance(v, str):
        try:
            return int(v) if v.lstrip("-").isdigit() else v
        except ValueError:
            return v
    if isinstance(v, list):
        return [norm(x) for x in v]
    return v


# ---------------------------------------------------------------- pixel decoders

def unpackbits(data: bytes) -> bytes:
    """PackBits (TIFF / DICOM RLE) decoder."""
    out, i = bytearray(), 0
    while i < len(data):
        h = data[i]
        i += 1
        if h < 128:
            out += data[i:i + h + 1]
            i += h + 1
        elif h > 128:
            out += bytes([data[i]]) * (257 - h)
            i += 1
    return bytes(out)


def rle_decode(frame: bytes, n_pixels: int, bytes_per_sample: int, samples: int) -> List[bytes]:
    nseg = struct.unpack_from("<I", frame, 0)[0]
    offs = list(struct.unpack_from("<15I", frame, 4))[:nseg] + [len(frame)]
    if nseg != bytes_per_sample * samples:
        raise ValueError("RLE: %d segments, expected %d" % (nseg, bytes_per_sample * samples))
    return [unpackbits(frame[offs[i]:offs[i + 1]])[:n_pixels] for i in range(nseg)]


class BitReader:
    def __init__(self, data: bytes) -> None:
        self.data, self.pos, self.acc, self.n = data, 0, 0, 0

    def bit(self) -> int:
        if self.n == 0:
            b = self.data[self.pos]
            self.pos += 1
            if b == 0xFF:
                nxt = self.data[self.pos]
                if nxt == 0:
                    self.pos += 1
                else:
                    raise ValueError("marker FF%02X inside entropy-coded data" % nxt)
            self.acc, self.n = b, 8
        self.n -= 1
        return (self.acc >> self.n) & 1

    def bits(self, k: int) -> int:
        v = 0
        for _ in range(k):
            v = (v << 1) | self.bit()
        return v


def jpeg_lossless_decode(cs: bytes) -> Tuple[int, int, int, List[int], Dict]:
    """Decode a single-component lossless JPEG (SOF3). Returns width, height, precision,
    samples and a description of what was found."""
    if cs[:2] != b"\xff\xd8":
        raise ValueError("no SOI")
    pos, tables, sof, info = 2, {}, None, {}
    while True:
        while cs[pos] != 0xFF:
            pos += 1
        marker = cs[pos + 1]
        pos += 2
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        seglen = struct.unpack_from(">H", cs, pos)[0]
        seg = cs[pos + 2:pos + seglen]
        if marker == 0xC3:
            p, y, x, nf = seg[0], *struct.unpack_from(">HH", seg, 1), seg[5]
            if nf != 1:
                raise ValueError("only one component supported")
            sof = (p, y, x)
            info["sof"] = "C3"
            info["precision"] = p
        elif marker in (0xC0, 0xC1, 0xC2) or 0xC5 <= marker <= 0xCF and marker not in (0xC8, 0xCC):
            raise ValueError("not a lossless Huffman JPEG (SOF%02X)" % marker)
        elif marker == 0xC4:
            q = 0
            while q < len(seg):
                tc_th = seg[q]
                counts = seg[q + 1:q + 17]
                nsym = sum(counts)
                syms = seg[q + 17:q + 17 + nsym]
                codes, code, k = {}, 0, 0
                for length in range(1, 17):
                    for _ in range(counts[length - 1]):
                        codes[(length, code)] = syms[k]
                        code += 1
                        k += 1
                    code <<= 1
                tables[tc_th & 0x0F] = codes
                q += 17 + nsym
        elif marker == 0xDA:
            ns = seg[0]
            table = tables[seg[2] >> 4]
            predictor, pt = seg[1 + 2 * ns], seg[3 + 2 * ns] & 0x0F
            info["predictor"] = predictor
            data_start = pos + seglen
            break
        pos += seglen
    p, height, width = sof
    br = BitReader(cs[data_start:])
    out = [0] * (width * height)
    for y in range(height):
        for x in range(width):
            code, length = 0, 0
            while True:
                code = (code << 1) | br.bit()
                length += 1
                if (length, code) in table:
                    s = table[(length, code)]
                    break
                if length > 16:
                    raise ValueError("bad Huffman code")
            if s == 0:
                d = 0
            elif s == 16:
                d = 32768
            else:
                v = br.bits(s)
                d = v if v >= (1 << (s - 1)) else v - (1 << s) + 1
            if x == 0 and y == 0:
                px = 1 << (p - pt - 1)
            elif y == 0:
                px = out[x - 1]
            elif x == 0:
                px = out[(y - 1) * width]
            else:
                a, b, c = out[y * width + x - 1], out[(y - 1) * width + x], out[(y - 1) * width + x - 1]
                px = [None, a, b, c, a + b - c, a + ((b - c) >> 1), b + ((a - c) >> 1), (a + b) >> 1][predictor]
            out[y * width + x] = (px + d) & 0xFFFF
    return width, height, p, out, info


def frames_from_fragments(df: DicomFile, nframes: int) -> List[bytes]:
    frags = df.ds[0x7FE00010].frags
    bot_raw, rest = frags[0], frags[1:]
    bot = list(struct.unpack("<%dI" % (len(bot_raw) // 4), bot_raw))
    if 0x7FE00001 in df.ds:
        eot = df.num(0x7FE00001)
        bot = eot
    if bot:
        # offsets are from the first byte of the first fragment's item tag
        starts, pos = [], 0
        for fr in rest:
            starts.append(pos)
            pos += 8 + len(fr)
        out = []
        for i, off in enumerate(bot):
            end = bot[i + 1] if i + 1 < len(bot) else pos
            out.append(b"".join(fr for s, fr in zip(starts, rest) if off <= s < end))
        return out
    if nframes == 1:
        return [b"".join(rest)]
    if len(rest) == nframes:
        return rest
    raise ValueError("cannot split %d fragments into %d frames without an offset table" % (len(rest), nframes))


def decode_pixels(df: DicomFile) -> Tuple[str, List]:
    """Returns (canonical kind, values) with frames in file order."""
    ds = df.ds
    rows, cols = df.int1(0x00280010), df.int1(0x00280011)
    nframes = df.int1(0x00280008, 1)
    samples = df.int1(0x00280002, 1)
    bits = df.int1(0x00280100)
    photometric = df.text(0x00280004)
    n = rows * cols
    if 0x7FE00008 in ds:
        raw = ds[0x7FE00008].value
        return "float32", list(struct.unpack("<%df" % (n * nframes), raw[:4 * n * nframes]))
    stored = df.int1(0x00280101, bits)
    signed = df.int1(0x00280103, 0)
    planar = df.int1(0x00280006, 0)
    el = ds[0x7FE00010]
    ts = df.ts
    words: List[int] = []
    colour: List[Tuple[int, ...]] = []
    if el.frags is not None:
        frames = frames_from_fragments(df, nframes)
        for fr in frames:
            if ts == "1.2.840.10008.1.2.5":
                segs = rle_decode(fr, n, bits // 8, samples)
                if samples == 3:
                    colour += list(zip(segs[0], segs[1], segs[2]))
                elif bits == 16:
                    words += [(segs[0][i] << 8) | segs[1][i] for i in range(n)]
                else:
                    words += list(segs[0])
            elif ts in ("1.2.840.10008.1.2.4.57", "1.2.840.10008.1.2.4.70"):
                w, h, _, vals, _ = jpeg_lossless_decode(fr)
                if (w, h) != (cols, rows):
                    raise ValueError("JPEG size %dx%d differs from Rows/Columns" % (w, h))
                words += vals
            else:
                raise ValueError("unsupported transfer syntax " + ts)
    else:
        raw = el.value
        if bits == 1:
            total = n * nframes
            return "bit", [(raw[i // 8] >> (i % 8)) & 1 for i in range(total)]
        if bits == 8 and samples == 3:
            per = n * 3
            for f in range(nframes):
                fr = raw[f * per:(f + 1) * per]
                if planar == 1:
                    colour += list(zip(fr[0:n], fr[n:2 * n], fr[2 * n:3 * n]))
                else:
                    colour += [tuple(fr[i * 3:i * 3 + 3]) for i in range(n)]
        elif bits == 8:
            words = list(raw[:n * nframes])
        elif bits == 16:
            words = list(struct.unpack(("<" if df.little else ">") + "%dH" % (n * nframes * samples), raw[:2 * n * nframes * samples]))
        else:
            raise ValueError("BitsAllocated %d" % bits)
    if colour:
        return ("ybr8" if photometric.startswith("YBR") else "rgb8"), colour
    mask = (1 << stored) - 1
    vals = [w & mask for w in words]
    if signed:
        vals = [v - (1 << stored) if v & (1 << (stored - 1)) else v for v in vals]
        return "int16", vals
    return ("uint8" if bits == 8 else "uint16"), vals


def canon_bytes(kind: str, vals: List) -> bytes:
    if kind == "bit":
        return bytes(vals)
    if kind in ("rgb8", "ybr8"):
        return bytes(c for v in vals for c in v)
    return struct.pack("<%d%s" % (len(vals), {"uint8": "B", "int16": "h", "uint16": "H", "float32": "f"}[kind]), *vals)


def check_stored(label: str, kind: str, vals: List, want: Dict, rows: int, cols: int) -> List[str]:
    errs = diff(label + " canonical", kind, want["canonical"])
    errs += diff(label + " count", len(vals), want["count"])
    errs += diff(label + " sha256", sha(canon_bytes(kind, vals)), want["sha256"])
    for f, r, c, v in want["samples"]:
        got = vals[f * rows * cols + r * cols + c]
        got = list(got) if isinstance(got, tuple) else got
        errs += diff(f"{label} pixel frame {f} row {r} col {c}", got, v)
    return errs


def frame_geometry(iop: List[float], ipp_list: List[List[float]], spacing: List[float]) -> List[List[float]]:
    r, c = iop[:3], iop[3:]
    n = [r[1] * c[2] - r[2] * c[1], r[2] * c[0] - r[0] * c[2], r[0] * c[1] - r[1] * c[0]]
    order = sorted(range(len(ipp_list)), key=lambda i: sum(ipp_list[i][a] * n[a] for a in range(3)))
    p0, p1 = ipp_list[order[0]], ipp_list[order[min(1, len(order) - 1)]]
    dz = [p1[a] - p0[a] for a in range(3)]
    # PixelSpacing is (row spacing, column spacing): row spacing is the step down a column
    m = [[r[a] * spacing[1], c[a] * spacing[0], dz[a], p0[a]] for a in range(3)]
    return m + [[0.0, 0.0, 0.0, 1.0]]


def floats(df: DicomFile, tag: int, ds: Optional[Item] = None) -> List[float]:
    return [float(x) for x in df.text(tag, ds).split("\\")]


def check_dicom_case(case: Dict) -> List[str]:
    data = read(case["file"])
    label = case["id"]
    errs = diff(label + " size", len(data), case["bytes"]) + diff(label + " sha256", sha(data), case["sha256"])
    df = DicomFile(data)
    errs += diff(label + " preamble", df.preamble, case["preamble"])
    errs += diff(label + " file meta", df.has_meta, case["file_meta"])
    errs += diff(label + " transfer syntax", df.ts, case["transfer_syntax"])
    errs += diff(label + " SOP class", df.text(0x00080016), case["sop_class"])
    for key, want in case.get("attributes", {}).items():
        tag = KEYWORD.get(key) or int(key, 16)
        e = df.ds.get(tag)
        if e is None:
            errs.append(f"{label}: {key} missing")
            continue
        got = decode_value(e, df.little, df.charset(), tag)
        errs += diff(f"{label} {key}", norm(got), norm(want))
    if "raw_patient_name_hex" in case:
        errs += diff(label + " raw PatientName bytes", df.ds[0x00100010].value.rstrip(b" ").hex(), case["raw_patient_name_hex"])
    px = case["pixel"]
    kind, vals = decode_pixels(df)
    errs += check_stored(label, kind, vals, px["stored"], px["rows"], px["columns"])
    if "value_length" in px:
        errs += diff(label + " pixel data length", len(df.ds[0x7FE00010].value), px["value_length"])
    enc = px.get("encapsulated")
    if enc:
        frags = df.ds[0x7FE00010].frags
        errs += diff(label + " fragments", len(frags) - 1, enc["fragments"])
        bot = list(struct.unpack("<%dI" % (len(frags[0]) // 4), frags[0]))
        errs += diff(label + " basic offset table", bot, enc["basic_offset_table"])
        if "extended_offset_table" in enc:
            errs += diff(label + " extended offset table", df.num(0x7FE00001), enc["extended_offset_table"])
            errs += diff(label + " extended offset lengths", df.num(0x7FE00002), enc["extended_offset_table_lengths"])
        if "rle_segments" in enc:
            errs += diff(label + " RLE segments", struct.unpack_from("<I", frags[1])[0], enc["rle_segments"])
        if "jpeg" in enc:
            _, _, _, _, info = jpeg_lossless_decode(frames_from_fragments(df, df.int1(0x00280008, 1))[0])
            errs += diff(label + " JPEG", info, enc["jpeg"])
    if "rgb_after_lut" in px:
        luts = [list(struct.unpack(("<" if df.little else ">") + "%dH" % (len(df.ds[t].value) // 2), df.ds[t].value))
                for t in (0x00281201, 0x00281202, 0x00281203)]
        errs += diff(label + " LUT data sha256", sha(struct.pack("<%dH" % sum(map(len, luts)), *(luts[0] + luts[1] + luts[2]))),
                     px["lut_sha256"])
        desc = df.num(0x00281101)
        first = desc[1]
        rgb = [tuple(lut[min(max(v - first, 0), len(lut) - 1)] >> 8 for lut in luts) for v in vals]
        errs += check_stored(label + " after LUT", "rgb8", rgb, px["rgb_after_lut"], px["rows"], px["columns"])
    if "rescale" in px:
        slope, inter = float(df.text(0x00281053) or px["rescale"]["slope"]), float(df.text(0x00281052) or px["rescale"]["intercept"])
        if "hu_sha256" in px:
            hu = [int(v * slope + inter) for v in vals]
            errs += diff(label + " HU sha256", sha(canon_bytes("int16", hu)), px["hu_sha256"])
    if "hu_sha256_by_position" in px:
        errs += check_enhanced(df, vals, px, label)
    if "overlay" in case:
        ov = case["overlay"]
        raw = df.ds[0x60003000].value
        n = df.int1(0x60000010) * df.int1(0x60000011)
        bits = [(raw[i // 8] >> (i % 8)) & 1 for i in range(n)]
        errs += diff(label + " overlay bits", sha(bytes(bits)), ov["sha256"])
        errs += diff(label + " overlay set bits", sum(bits), ov["set_bits"])
        errs += diff(label + " overlay origin", df.num(0x60000050), ov["origin"])
    if "sequences" in case:
        errs += check_sequences(df, case["sequences"], label)
    return errs


def check_enhanced(df: DicomFile, vals: List[int], px: Dict, label: str) -> List[str]:
    shared = df.ds[0x52009229].items[0]
    per = df.ds[0x52009230].items
    meas = shared[0x00289110].items[0]
    orient = shared[0x00209116].items[0]
    trans = shared[0x00289145].items[0]
    spacing = floats(df, 0x00280030, meas)
    iop = floats(df, 0x00200037, orient)
    slope, inter = float(df.text(0x00281053, trans)), float(df.text(0x00281052, trans))
    ipps = [floats(df, 0x00200032, item[0x00209113].items[0]) for item in per]
    in_stack = [df.int1(0x00209057, ds=item[0x00209111].items[0]) for item in per]
    errs = diff(label + " frame order from InStackPositionNumber", [s - 1 for s in in_stack], px["frame_slice_index"])
    n = px["rows"] * px["columns"]
    r, c = iop[:3], iop[3:]
    nrm = [r[1] * c[2] - r[2] * c[1], r[2] * c[0] - r[0] * c[2], r[0] * c[1] - r[1] * c[0]]
    order = sorted(range(len(per)), key=lambda i: sum(ipps[i][a] * nrm[a] for a in range(3)))
    hu = [int(vals[f * n + i] * slope + inter) for f in order for i in range(n)]
    errs += diff(label + " HU by position sha256", sha(canon_bytes("int16", hu)), px["hu_sha256_by_position"])
    errs += close(label + " affine (LPS)", frame_geometry(iop, ipps, spacing), px["affine_lps"], 1e-6)
    return errs


def check_sequences(df: DicomFile, want: Dict, label: str) -> List[str]:
    errs = []
    ris = df.ds[0x00081140].items
    w = want["ReferencedImageSequence"]
    errs += diff(label + " ReferencedImageSequence items", len(ris), w["items"])
    errs += diff(label + " item element counts", [len(i) for i in ris], w["item_element_counts"])
    nested = ris[1][0x00081140].items[0]
    errs += diff(label + " nested ReferencedSOPInstanceUID", df.text(0x00081155, nested), w["nested_ReferencedSOPInstanceUID"])
    errs += diff(label + " empty sequence items", len(df.ds[0x00081115].items), want["00081115"]["items"])
    errs += diff(label + " private sequence items", len(df.ds[0x00291010].items), want["00291010"]["items"])
    un = df.ds[0x00291020]
    errs += diff(label + " UN sequence parsed", un.vr, "UN-SQ")
    errs += diff(label + " UN sequence items", len(un.items), want["00291020"]["items"])
    errs += diff(label + " UN item ReferencedSOPInstanceUID", un.items[0][0x00081155].value.rstrip(b"\0").decode(),
                 want["00291020"]["item_ReferencedSOPInstanceUID"])
    return errs


def check_series(s: Dict) -> List[str]:
    errs, ipps, by_k, iop, spacing = [], [], {}, None, None
    for f in s["files"]:
        data = read(f["file"])
        label = f["file"]
        errs += diff(label + " sha256", sha(data), f["sha256"])
        df = DicomFile(data)
        errs += diff(label + " InstanceNumber", df.int1(0x00200013), f["instance_number"])
        errs += diff(label + " SOPInstanceUID", df.text(0x00080018), f["sop_instance"])
        ipp = floats(df, 0x00200032)
        errs += close(label + " ImagePositionPatient", [ipp], [f["image_position"]], 1e-9)
        iop, spacing = floats(df, 0x00200037), floats(df, 0x00280030)
        errs += close(label + " ImageOrientationPatient", [iop], [s["volume"]["image_orientation"]], 1e-9)
        errs += close(label + " PixelSpacing", [spacing], [s["volume"]["pixel_spacing"]], 1e-9)
        kind, vals = decode_pixels(df)
        errs += check_stored(label, kind, vals, f["pixel"], df.int1(0x00280010), df.int1(0x00280011))
        slope, inter = float(df.text(0x00281053)), float(df.text(0x00281052))
        ipps.append(ipp)
        by_k[tuple(ipp)] = [int(v * slope + inter) for v in vals]
    r, c = iop[:3], iop[3:]
    nrm = [r[1] * c[2] - r[2] * c[1], r[2] * c[0] - r[0] * c[2], r[0] * c[1] - r[1] * c[0]]
    ordered = sorted(ipps, key=lambda p: sum(p[a] * nrm[a] for a in range(3)))
    hu = [v for p in ordered for v in by_k[tuple(p)]]
    errs += diff("series HU sha256", sha(canon_bytes("int16", hu)), s["volume"]["hu_sha256"])
    errs += close("series affine (LPS)", frame_geometry(iop, ipps, spacing), s["volume"]["affine_lps"], 1e-6)
    errs += check_dicomdir(s)
    return errs


def check_dicomdir(s: Dict) -> List[str]:
    d = s["dicomdir"]
    data = read(d["file"])
    errs = diff("DICOMDIR sha256", sha(data), d["sha256"])
    df = DicomFile(data)
    errs += diff("DICOMDIR SOP class", df.meta[0x00020002].value.rstrip(b"\0").decode(), "1.2.840.10008.1.3.10")
    errs += diff("DICOMDIR FileSetID", df.text(0x00041130), d["file_set_id"])
    recs = {item.offset: item for item in df.ds[0x00041220].items}
    u32 = lambda item, tag: struct.unpack("<I", item[tag].value)[0]
    walked, images = [], []

    def walk(offset: int) -> None:
        while offset:
            item = recs.get(offset)
            if item is None:
                errs.append(f"DICOMDIR: no record at offset {offset}")
                return
            rtype = df.text(0x00041430, item)
            walked.append(rtype)
            if rtype == "IMAGE":
                images.append(item)
            walk(u32(item, 0x00041420))
            offset = u32(item, 0x00041400)

    walk(u32(df.ds, 0x00041200))
    errs += diff("DICOMDIR records walked", walked, d["records"])
    base = os.path.dirname(fpath(d["file"]))
    want = {f["file"].split("/")[-1]: f["sop_instance"] for f in s["files"]}
    for item in images:
        fid = df.text(0x00041500, item).split("\\")
        p = os.path.join(base, *fid)
        if not os.path.exists(p):
            errs.append(f"DICOMDIR: referenced file {fid} missing")
            continue
        errs += diff(f"DICOMDIR {fid} SOP instance", df.text(0x00041511, item), want.get(fid[-1]))
        ref = DicomFile(open(p, "rb").read())
        errs += diff(f"DICOMDIR {fid} matches file", df.text(0x00041511, item), ref.text(0x00080018))
    return errs


# ================================================================ volumes

NIFTI_DT = {2: ("uint8", "B"), 4: ("int16", "h"), 16: ("float32", "f"), 128: ("rgb8", None), 512: ("uint16", "H")}


def quat_affine(b: float, c: float, d: float, qoff, pixdim) -> List[List[float]]:
    a = math.sqrt(max(0.0, 1.0 - (b * b + c * c + d * d)))
    R = [[a * a + b * b - c * c - d * d, 2 * (b * c - a * d), 2 * (b * d + a * c)],
         [2 * (b * c + a * d), a * a + c * c - b * b - d * d, 2 * (c * d - a * b)],
         [2 * (b * d - a * c), 2 * (c * d + a * b), a * a + d * d - c * c - b * b]]
    qfac = -1.0 if pixdim[0] < 0 else 1.0
    sc = [pixdim[1], pixdim[2], pixdim[3] * qfac]
    return [[R[r][k] * sc[k] for k in range(3)] + [qoff[r]] for r in range(3)] + [[0.0, 0.0, 0.0, 1.0]]


def read_nifti(files: List[str]) -> Dict:
    hdr = read(files[0])
    if files[0].endswith(".gz"):
        hdr = gzip.decompress(hdr)
    out: Dict = {}
    for e in "<>":
        size = struct.unpack_from(e + "i", hdr, 0)[0]
        if size in (348, 540):
            break
    else:
        raise ValueError("not NIfTI: sizeof_hdr")
    out["endian"] = "little" if e == "<" else "big"
    if size == 348:
        out["magic"] = hdr[344:348]
        dim = struct.unpack_from(e + "8h", hdr, 40)
        intent_code, datatype, bitpix = struct.unpack_from(e + "3h", hdr, 68)
        pixdim = struct.unpack_from(e + "8f", hdr, 76)
        vox_offset, slope, inter = struct.unpack_from(e + "3f", hdr, 108)
        qform, sform = struct.unpack_from(e + "2h", hdr, 252)
        q = struct.unpack_from(e + "6f", hdr, 256)
        srow = struct.unpack_from(e + "12f", hdr, 280)
        out["intent_name"] = hdr[328:344].rstrip(b"\0")
        out["xyzt_units"] = hdr[123]
        out["cal"] = struct.unpack_from(e + "2f", hdr, 124)[::-1]
        out["dim_info"], out["slice_code"] = hdr[39], hdr[122]
        out["slice_duration"] = struct.unpack_from(e + "f", hdr, 132)[0]
        out["extension"] = hdr[348:352]
    else:
        out["magic"] = hdr[4:12]
        datatype, bitpix = struct.unpack_from(e + "2h", hdr, 12)
        dim = struct.unpack_from(e + "8q", hdr, 16)
        pixdim = struct.unpack_from(e + "8d", hdr, 104)
        vox_offset = struct.unpack_from(e + "q", hdr, 168)[0]
        slope, inter = struct.unpack_from(e + "2d", hdr, 176)
        qform, sform = struct.unpack_from(e + "2i", hdr, 344)
        q = struct.unpack_from(e + "6d", hdr, 352)
        srow = struct.unpack_from(e + "12d", hdr, 400)
        intent_code = struct.unpack_from(e + "i", hdr, 504)[0]
    out.update(size=size, dims=list(dim[1:1 + dim[0]]), datatype=datatype, bitpix=bitpix, pixdim=list(pixdim),
               vox_offset=int(vox_offset), slope=slope, inter=inter, qform_code=qform, sform_code=sform,
               intent_code=intent_code)
    out["qform"] = quat_affine(q[0], q[1], q[2], q[3:6], pixdim) if qform > 0 else None
    out["sform"] = [list(srow[0:4]), list(srow[4:8]), list(srow[8:12]), [0.0, 0.0, 0.0, 1.0]] if sform > 0 else None
    data = read(files[1]) if len(files) > 1 else hdr
    if len(files) > 1 and files[1].endswith(".gz"):
        data = gzip.decompress(data)
    out["voxels"] = data[out["vox_offset"]:]
    return out


def voxels(dtype: str, raw: bytes, count: int, little: bool) -> List:
    if dtype == "rgb8":
        return [tuple(raw[i * 3:i * 3 + 3]) for i in range(count)]
    code = {"uint8": "B", "int16": "h", "uint16": "H", "float32": "f"}[dtype]
    return list(struct.unpack(("<" if little else ">") + "%d%s" % (count, code), raw[:count * struct.calcsize(code)]))


def check_values(label: str, case: Dict, dtype: str, vals: List, phantom_dtype: str,
                 slope: float = 1.0, inter: float = 0.0) -> List[str]:
    errs = diff(label + " stored dtype", dtype, case["stored"]["dtype"])
    errs += diff(label + " stored sha256", sha(canon_bytes(dtype, vals)), case["stored"]["sha256"])
    if (slope, inter) != (1.0, 0.0):
        scaled = [v * slope + inter for v in vals]
        vals = [int(v) for v in scaled] if phantom_dtype in ("int16", "uint8", "uint16") else scaled
    errs += diff(label + " value sha256", sha(canon_bytes(phantom_dtype, vals)), case["value_sha256"])
    return errs


PHANTOM_DTYPE = {p["name"]: p["dtype"] for p in MAN["phantoms"]}


def check_file_hashes(case: Dict) -> List[str]:
    errs = []
    for f in case["files"]:
        data = read(f["file"])
        errs += diff(f["file"] + " size", len(data), f["bytes"]) + diff(f["file"] + " sha256", sha(data), f["sha256"])
    return errs


def check_nifti(case: Dict) -> List[str]:
    label = case["id"]
    files = [f["file"] for f in case["files"]]
    n = read_nifti(files)
    errs = diff(label + " dims", n["dims"], case["dims"])
    count = math.prod(n["dims"])
    dtype = NIFTI_DT[n["datatype"]][0]
    little = n["endian"] == "little"
    if case["format"].startswith("NIfTI-2"):
        errs += diff(label + " magic", n["magic"], b"n+2\0\r\n\x1a\n")
    elif len(files) == 2:
        errs += diff(label + " magic", n["magic"], b"ni1\0") + diff(label + " vox_offset", n["vox_offset"], 0)
    else:
        errs += diff(label + " magic", n["magic"], b"n+1\0")
    if "endian" in case:
        errs += diff(label + " endian", n["endian"], case["endian"])
    if "vox_offset" in case:
        errs += diff(label + " vox_offset", n["vox_offset"], case["vox_offset"])
    slope, inter = n["slope"], n["inter"]
    if slope == 0:
        slope, inter = 1.0, 0.0
    if "scaling" in case:
        errs += diff(label + " scaling", (slope, inter), (case["scaling"]["slope"], case["scaling"]["inter"]))
    errs += check_values(label, case, dtype, voxels(dtype, n["voxels"], count, little), PHANTOM_DTYPE[case["phantom"]], slope, inter)
    g = case["geometry"]
    affine = n["sform"] if n["sform"] is not None else n["qform"]
    if "affine_ras_sform" in g:
        errs += close(label + " qform affine", n["qform"], g["affine_ras"], 1e-5)
        errs += close(label + " sform affine", n["sform"], g["affine_ras_sform"], 1e-5)
        errs += diff(label + " codes", (n["qform_code"], n["sform_code"]), (g["qform_code"], g["sform_code"]))
        errs += diff(label + " intent", (n["intent_code"], n["intent_name"]), (1002, b"labels"))
    else:
        errs += diff(label + " affine source", "sform" if n["sform"] is not None else "qform", g["source"])
        errs += close(label + " affine (RAS)", affine, g["affine_ras"], 1e-5)
        if n["qform"] is not None and n["sform"] is not None:
            errs += close(label + " qform agrees with sform", n["qform"], n["sform"], 1e-5)
    if "tr_seconds" in g:
        errs += diff(label + " TR", n["pixdim"][4], g["tr_seconds"]) + diff(label + " xyzt_units", n["xyzt_units"], 10)
        errs += diff(label + " dim_info/slice_code", (n["dim_info"], n["slice_code"]), (57, 1))
    if case["id"].startswith("v05"):
        errs += diff(label + " extension flag", n["extension"], b"\1\0\0\0")
    return errs


def check_analyze(case: Dict) -> List[str]:
    label = case["id"]
    hdr, img = read(case["files"][0]["file"]), read(case["files"][1]["file"])
    errs = diff(label + " sizeof_hdr", struct.unpack_from("<i", hdr, 0)[0], 348)
    errs += diff(label + " no NIfTI magic", hdr[344:348] in (b"ni1\0", b"n+1\0"), False)
    dim = struct.unpack_from("<8h", hdr, 40)
    errs += diff(label + " dims", list(dim[1:1 + dim[0]]), case["dims"])
    datatype = struct.unpack_from("<h", hdr, 70)[0]
    pixdim = struct.unpack_from("<8f", hdr, 76)
    errs += diff(label + " spacing", [round(x, 6) for x in pixdim[1:4]], case["geometry"]["spacing"])
    errs += diff(label + " SPM origin", list(struct.unpack_from("<3h", hdr, 253)), case["geometry"]["spm_origin_voxel"])
    dtype = NIFTI_DT[datatype][0]
    errs += check_values(label, case, dtype, voxels(dtype, img, math.prod(case["dims"]), True), PHANTOM_DTYPE[case["phantom"]])
    return errs


def parse_meta_header(data: bytes) -> Tuple[Dict[str, str], int]:
    fields, pos = {}, 0
    while True:
        end = data.index(b"\n", pos)
        line = data[pos:end].decode("ascii").strip()
        pos = end + 1
        key, _, value = line.partition("=")
        fields[key.strip()] = value.strip()
        if key.strip() == "ElementDataFile":
            return fields, pos


MET = {"MET_SHORT": "int16", "MET_UCHAR": "uint8", "MET_FLOAT": "float32"}


def check_metaimage(case: Dict) -> List[str]:
    label = case["id"]
    first = case["files"][0]["file"]
    data = read(first)
    h, pos = parse_meta_header(data)
    dims = [int(x) for x in h["DimSize"].split()]
    errs = diff(label + " dims", dims, case["dims"])
    if h["ElementDataFile"] == "LOCAL":
        raw = data[pos:]
    else:
        raw = read(os.path.dirname(first) + "/" + h["ElementDataFile"])
    if h.get("CompressedData") == "True":
        errs += diff(label + " CompressedDataSize", int(h["CompressedDataSize"]), len(raw))
        raw = zlib.decompress(raw)
    channels = int(h.get("ElementNumberOfChannels", "1"))
    dtype = "rgb8" if channels == 3 else MET[h["ElementType"]]
    little = h["BinaryDataByteOrderMSB"] != "True"
    errs += check_values(label, case, dtype, voxels(dtype, raw, math.prod(dims), little), PHANTOM_DTYPE[case["phantom"]])
    nd = int(h["NDims"])
    tm = [float(x) for x in h["TransformMatrix"].split()]
    sp = [float(x) for x in h["ElementSpacing"].split()]
    off = [float(x) for x in h["Offset"].split()]
    # MetaIO lists the direction of axis 0, then axis 1, ... (nd values each)
    m = [[tm[a * nd + r] * sp[a] for a in range(3)] + [off[r]] for r in range(3)] + [[0.0, 0.0, 0.0, 1.0]]
    errs += close(label + " affine (LPS)", m, case["geometry"]["affine_lps"], 1e-9)
    return errs


def parse_nrrd(data: bytes) -> Tuple[Dict[str, str], int]:
    if not data.startswith(b"NRRD000"):
        raise ValueError("no NRRD magic")
    fields, pos = {}, data.index(b"\n") + 1
    while pos < len(data):
        end = data.find(b"\n", pos)
        end = len(data) if end < 0 else end
        line = data[pos:end].decode("ascii")
        pos = end + 1
        if line == "":
            break
        if line.startswith("#"):
            continue
        key, _, value = line.partition(": ")
        fields[key] = value
    return fields, pos


NRRD_T = {"short": "int16", "uchar": "uint8", "float": "float32"}


def check_nrrd(case: Dict) -> List[str]:
    label = case["id"]
    first = case["files"][0]["file"]
    data = read(first)
    h, pos = parse_nrrd(data)
    sizes = [int(x) for x in h["sizes"].split()]
    kinds = h.get("kinds", "").split()
    rgb = kinds[:1] == ["RGB-color"]
    dims = sizes[1:] + [1] if rgb else sizes
    errs = diff(label + " dims", dims, case["dims"])
    raw = read(os.path.dirname(first) + "/" + h["data file"]) if "data file" in h else data[pos:]
    dtype = "rgb8" if rgb else NRRD_T[h["type"]]
    count = math.prod(dims)
    if h["encoding"] == "gzip":
        raw = gzip.decompress(raw)
    if h["encoding"] == "ascii":
        vals = [int(x) for x in raw.split()]
        errs += diff(label + " ascii count", len(vals), count)
    else:
        vals = voxels(dtype, raw, count, h.get("endian", "little") == "little")
    errs += check_values(label, case, dtype, vals, PHANTOM_DTYPE[case["phantom"]])
    if "space directions" in h:
        vecs = [v for v in h["space directions"].split() if v != "none"]
        dirs = [[float(x) for x in v.strip("()").split(",")] for v in vecs]
        origin = [float(x) for x in h["space origin"].strip("()").split(",")]
        errs += diff(label + " space", h["space"], "left-posterior-superior")
        m = [[dirs[a][r] for a in range(3)] + [origin[r]] for r in range(3)] + [[0.0, 0.0, 0.0, 1.0]]
        errs += close(label + " affine (LPS)", m, case["geometry"]["affine_lps"], 1e-9)
    else:
        errs += diff(label + " spacings", [float(x) for x in h["spacings"].split()[1:]], case["geometry"]["spacing"])
    return errs


def check_mgh(case: Dict) -> List[str]:
    label = case["id"]
    data = read(case["files"][0]["file"])
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    version, w, h, d, nframes, typ, dof = struct.unpack_from(">7i", data, 0)
    good = struct.unpack_from(">h", data, 28)[0]
    sp = struct.unpack_from(">3f", data, 30)
    mdc = struct.unpack_from(">9f", data, 42)
    c_ras = struct.unpack_from(">3f", data, 78)
    errs = diff(label + " version/type/goodRAS", (version, typ, good, nframes), (1, 4, 1, 1))
    errs += diff(label + " dims", [w, h, d], case["dims"])
    count = w * h * d
    vals = list(struct.unpack_from(">%dh" % count, data, 284))
    errs += check_values(label, case, "int16", vals, PHANTOM_DTYPE[case["phantom"]])
    errs += diff(label + " tail (TR, flip, TE, TI)", len(data) - 284 - 2 * count, 16)
    M = [[mdc[a * 3 + r] * sp[a] for a in range(3)] for r in range(3)]
    centre = [w / 2.0, h / 2.0, d / 2.0]
    p0 = [c_ras[r] - sum(M[r][a] * centre[a] for a in range(3)) for r in range(3)]
    m = [M[r] + [p0[r]] for r in range(3)] + [[0.0, 0.0, 0.0, 1.0]]
    errs += close(label + " affine (RAS)", m, case["geometry"]["affine_ras"], case["geometry"].get("tolerance", 1e-5))
    return errs


VOLUME_CHECK = {"NIfTI": check_nifti, "Analyze": check_analyze, "MetaImage": check_metaimage, "NRRD": check_nrrd,
                "MGH": check_mgh, "MGZ": check_mgh}


# ================================================================ third-party files

def netcdf_dims(data: bytes) -> Dict[str, int]:
    if data[:3] != b"CDF":
        raise ValueError("not netCDF classic")
    pos = 8
    tag, n = struct.unpack_from(">II", data, pos)
    pos += 8
    dims = {}
    if tag == 0x0A:
        for _ in range(n):
            ln = struct.unpack_from(">I", data, pos)[0]
            name = data[pos + 4:pos + 4 + ln].decode()
            pos += 4 + (ln + 3) // 4 * 4
            dims[name] = struct.unpack_from(">I", data, pos)[0]
            pos += 4
    return dims


def j2k_siz(frag: bytes) -> Dict:
    i = frag.find(b"\xff\x4f\xff\x51")
    if i < 0:
        raise ValueError("no SOC+SIZ")
    p = i + 4
    _, _, xsiz, ysiz, xo, yo = struct.unpack_from(">HHIIII", frag, p)
    csiz = struct.unpack_from(">H", frag, p + 36)[0]
    return {"width": xsiz - xo, "height": ysiz - yo, "components": csiz, "jp2_wrapper": frag[4:8] == b"jP  "}


def check_third_party(entry: Dict) -> List[str]:
    rel = entry["file"]
    p = os.path.join(ROOT, *rel.split("/"))
    data = open(p, "rb").read()
    label = rel
    errs = diff(label + " size", len(data), entry["bytes"]) + diff(label + " sha256", sha(data), entry["sha256"])
    exp = entry.get("expect", {})
    kind = entry["format"]
    if kind.startswith("NIfTI"):
        n = read_nifti([os.path.relpath(p, F).replace(os.sep, "/")])
        errs += diff(label + " dims", n["dims"], exp["dims"])
        errs += diff(label + " datatype", NIFTI_DT.get(n["datatype"], (n["datatype"],))[0], exp["dtype"])
        errs += diff(label + " header size", n["size"], exp["sizeof_hdr"])
    elif kind == "MGZ":
        raw = gzip.decompress(data)
        version, w, h, d, nframes, typ = struct.unpack_from(">6i", raw, 0)
        errs += diff(label + " dims", [w, h, d, nframes], exp["dims"]) + diff(label + " type", typ, exp["mgh_type"])
    elif kind == "MINC1":
        errs += diff(label + " netCDF dims", netcdf_dims(data), exp["netcdf_dims"])
    elif kind == "MINC2":
        errs += diff(label + " HDF5 signature", data[:8], b"\x89HDF\r\n\x1a\n")
    elif kind == "ECAT7":
        errs += diff(label + " magic", data[:14].rstrip(b"\0"), exp["magic"].encode())
    elif kind == "PAR":
        text = data.decode("latin-1")
        lines = [ln for ln in text.splitlines() if ln.strip() and not ln.startswith(("#", "."))]
        rows = [ln.split() for ln in lines]
        errs += diff(label + " image lines", len(rows), exp["image_lines"])
        errs += diff(label + " recon resolution, bits", sorted({(int(r[9]), int(r[10]), int(r[7])) for r in rows}),
                     [tuple(exp["recon_resolution_bits"])])
    elif kind == "REC":
        errs += diff(label + " size from PAR", len(data), exp["image_lines"] * exp["bytes_per_image"])
    elif kind == "DICOM":
        df = DicomFile(data)
        errs += diff(label + " transfer syntax", df.ts, exp["transfer_syntax"])
        errs += diff(label + " rows/columns", [df.int1(0x00280010), df.int1(0x00280011)], exp["rows_columns"])
        errs += diff(label + " photometric", df.text(0x00280004), exp["photometric"])
        for key, want in exp.get("empty_or_absent", {}).items():
            got = df.text(int(key, 16))
            errs += diff(f"{label} {key} (de-identification)", got or "", want)
        frags = df.ds[0x7FE00010].frags
        siz = j2k_siz(b"".join(frags[1:]))
        errs += diff(label + " J2K SIZ", siz, exp["j2k_siz"])
    return errs


# ================================================================ main

def main() -> int:
    results: List[Tuple[str, List[str]]] = []
    for s in MAN["dicom_series"]:
        results.append((f"dicom series {s['id']} + DICOMDIR", check_series(s)))
    for case in MAN["dicom"]:
        try:
            errs = check_dicom_case(case)
        except Exception as e:  # a reader crash is a failure of that file, not of the run
            errs = [f"{case['id']}: {type(e).__name__}: {e}"]
        results.append((f"dicom {case['id']}", errs))
    for case in MAN["volumes"]:
        fn = VOLUME_CHECK[case["format"].split()[0].split("-")[0]]
        try:
            errs = check_file_hashes(case) + fn(case)
        except Exception as e:
            errs = [f"{case['id']}: {type(e).__name__}: {e}"]
        results.append((f"{case['format']} {case['id']}", errs))
    tp = []
    for entry in MAN["third_party"]["files"]:
        try:
            tp += check_third_party(entry)
        except Exception as e:
            tp.append(f"{entry['file']}: {type(e).__name__}: {e}")
    with open(os.path.join(ROOT, "third-party", "SOURCES.md"), encoding="utf-8") as f:
        sources_md = f.read()
    for entry in MAN["third_party"]["files"]:
        if entry["sha256"] not in sources_md or entry["url"] not in sources_md:
            tp.append(f"{entry['file']}: URL or SHA-256 missing from third-party/SOURCES.md")
    on_disk_tp = sorted(os.path.relpath(os.path.join(d, f), ROOT).replace(os.sep, "/")
                        for d, _, fs in os.walk(os.path.join(ROOT, "third-party")) for f in fs)
    kept = {e["file"] for e in MAN["third_party"]["files"]} | {o["license_file"] for o in MAN["third_party"]["origins"]}
    kept |= {o["provenance_file"] for o in MAN["third_party"]["origins"] if "provenance_file" in o}
    for rel in on_disk_tp:
        if rel not in kept and not rel.endswith(("SOURCES.md", "sources.json", "fetch_third_party.py")):
            tp.append(f"{rel}: in third-party/ but not recorded in sources.json")
    results.append((f"third-party ({len(MAN['third_party']['files'])} files)", tp))
    on_disk = sorted(os.path.relpath(os.path.join(d, f), F).replace(os.sep, "/") for d, _, fs in os.walk(F) for f in fs)
    listed = sorted([f["file"] for s in MAN["dicom_series"] for f in s["files"]] + [s["dicomdir"]["file"] for s in MAN["dicom_series"]]
                    + [c["file"] for c in MAN["dicom"]] + [f["file"] for c in MAN["volumes"] for f in c["files"]])
    results.append(("formats/ holds exactly the manifest's files", diff("files", on_disk, listed)
                    + diff("count", len(on_disk), MAN["formats_file_count"])))
    bad = 0
    for name, errs in results:
        print(("OK   " if not errs else "BAD  ") + name)
        for e in errs[:10]:
            print("       " + e)
        bad += bool(errs)
    if bad:
        print(f"{bad} group(s) failed")
        return 1
    print("ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
