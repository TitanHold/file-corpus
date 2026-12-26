#!/usr/bin/env python3
"""
crosscheck_tools.py: read the ui-edge files with reference tools, when they are installed, and compare
what they find with manifest.json. Optional: not run in CI. Prints one line per check: OK, KNOWN (a
documented difference), DIFF (the tool disagrees; the line says how), or SKIP (tool missing).

Tools used: Pillow (libpng, libwebp, its ICO and APNG readers, FreeType), ImageMagick (convert to raw
RGBA), ffmpeg (PNG, APNG and WebP decoders), fontconfig's fc-query, xmllint, gzip and file. Not used
because they were not available where this was written: a browser (SVG rendering, the .pak files in
Chrome), rsvg-convert, dwebp, pngcheck, ttx/fontTools, ots-sanitise and Windows icon rendering.

Usage:  python3 crosscheck_tools.py
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
from typing import List

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "formats")
with open(os.path.join(ROOT, "manifest.json"), encoding="utf-8") as _mf:
    M = json.load(_mf)
BY = {it["id"]: it for it in M["items"]}
results: List[str] = []


def report(status: str, what: str, detail: str = "") -> None:
    line = f"{status:<5} {what}" + (f": {detail}" if detail else "")
    results.append(line)
    print(line)


def path(iid: str) -> str:
    return os.path.join(OUT, BY[iid]["file"])


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def have(tool: str) -> bool:
    if shutil.which(tool):
        return True
    report("SKIP", tool, "not installed")
    return False


def pillow_checks() -> None:
    try:
        from PIL import Image, ImageFont
    except ImportError:
        report("SKIP", "Pillow", "not installed")
        return
    for iid, it in BY.items():
        if it["kind"] not in ("png", "webp"):
            continue
        im = Image.open(path(iid))
        im.load()
        ok = im.size == (it["width"], it["height"]) and sha(im.convert("RGBA").tobytes()) == it["rgba8_sha256"]
        if "gray16_be_sha256" in it:
            raw = im.tobytes()  # mode I;16: little-endian samples
            be = b"".join(raw[k + 1:k + 2] + raw[k:k + 1] for k in range(0, len(raw), 2))
            ok = im.mode == "I;16" and sha(be) == it["gray16_be_sha256"]
            report("OK" if ok else "DIFF", f"Pillow {iid}: 16-bit samples")
            continue
        report("OK" if ok else "DIFF", f"Pillow {iid}: pixels", f"{im.format} {im.mode}")
        if "apng" in it:
            im.seek(1)
            ok = sha(im.convert("RGBA").tobytes()) == it["apng"]["canvas_after_frame2_rgba8_sha256"]
            report("OK" if ok else "DIFF", f"Pillow {iid}: frame 2 composited", f"{im.n_frames} frames")
    ico = BY["i01-multi-size-ico"]
    for e in ico["entries"]:
        im = Image.open(path("i01-multi-size-ico"))
        im.size = (e["width"], e["height"])
        im.load()
        ok = sha(im.convert("RGBA").tobytes()) == e["rgba8_sha256"]
        report("OK" if ok else "DIFF", f"Pillow i01 {e['width']}x{e['height']} {e['encoding']}")
    from PIL import ImageDraw
    ttf = BY["f01-ttf"]
    for iid in ("f01-ttf", "f02-woff"):
        font = ImageFont.truetype(path(iid), 1000)  # 1000 px per em: one pixel per font unit
        bad = []
        for ch, glyph in (("A", "A"), ("o", "o"), ("\u00c4", "Adieresis"), ("\U0001F170", "A")):
            im = Image.new("L", (2000, 2000))
            ImageDraw.Draw(im).text((500, 1500), ch, font=font, fill=255, anchor="ls")
            x0, y0, x1, y1 = im.getbbox()
            ink = [x0 - 500, 1500 - y1, x1 - 500, 1500 - y0]
            if ink != ttf["bboxes"][ttf["glyph_order"].index(glyph)]:
                bad.append(f"{glyph} ink {ink}")
        adv = font.getlength("Ao ") == sum(ttf["advances"][ttf["glyph_order"].index(g)] for g in ("A", "o", "space"))
        ok = font.getname() == (ttf["family"], ttf["style"]) and adv and not bad
        report("OK" if ok else "DIFF", f"FreeType (Pillow) {iid}: names, advances, rendered ink boxes of A, o, "
               "the composite, U+1F170 through cmap format 12", "; ".join(bad))


def _find_imagemagick() -> List[str] | None:
    """Locate ImageMagick without mistaking Windows C:\\Windows\\System32\\convert.exe for it."""
    for cmd in ("magick", "convert"):
        exe = shutil.which(cmd)
        if not exe:
            continue
        try:
            ver = subprocess.run([exe, "-version"], capture_output=True, timeout=5)
        except OSError:
            continue
        if b"ImageMagick" in ver.stdout or b"ImageMagick" in ver.stderr:
            return [exe]
    return None


def magick_checks() -> None:
    im_cmd = _find_imagemagick()
    if not im_cmd:
        report("SKIP", "ImageMagick: not installed")
        return
    for iid, it in BY.items():
        if it["kind"] not in ("png", "webp") or "gray16_be_sha256" in it:
            continue
        r = subprocess.run([*im_cmd, path(iid) + ("[0]" if "apng" in it else ""), "-depth", "8", "rgba:-"],
                           capture_output=True)
        ok = r.returncode == 0 and sha(r.stdout) == it["rgba8_sha256"]
        report("OK" if ok else "DIFF", f"ImageMagick {iid}", r.stderr.decode(errors="replace")[:120])
    for k, e in enumerate(BY["i01-multi-size-ico"]["entries"]):
        r = subprocess.run([*im_cmd, f"{path('i01-multi-size-ico')}[{k}]", "-depth", "8", "rgba:-"], capture_output=True)
        got = r.stdout
        exp = e["rgba8_sha256"]
        report("OK" if sha(got) == exp else "DIFF", f"ImageMagick i01 entry {k} ({e['encoding']})")


def ffmpeg_checks() -> None:
    if not have("ffmpeg"):
        return
    for iid, it in BY.items():
        if it["kind"] not in ("png", "webp") or "gray16_be_sha256" in it:
            continue
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", path(iid), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt",
                            "rgba", "-"], capture_output=True)
        ok = sha(r.stdout) == it["rgba8_sha256"]
        report("OK" if ok else "DIFF", f"ffmpeg {iid}", r.stderr.decode(errors="replace")[:120])
    it = BY["g05-apng"]
    r = subprocess.run(["ffmpeg", "-v", "error", "-f", "apng", "-i", path("g05-apng"), "-fps_mode", "passthrough", "-frames:v", "2", "-f", "rawvideo",
                        "-pix_fmt", "rgba", "-"], capture_output=True)
    n = it["width"] * it["height"] * 4
    frames = [r.stdout[k:k + n] for k in range(0, len(r.stdout), n)]
    ok = len(frames) == 2 and sha(frames[1]) == it["apng"]["canvas_after_frame2_rgba8_sha256"]
    report("OK" if ok else "DIFF", "ffmpeg APNG g05: two frames, frame 2 composited", f"{len(frames)} frames")


def tool_checks() -> None:
    if have("fc-query"):
        for iid in ("f01-ttf", "f02-woff"):
            r = subprocess.run(["fc-query", "-f", "%{family}|%{style}|%{fontformat}|%{charset}\n", path(iid)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            parts = r.stdout.strip().split("|")
            if r.returncode == 0 and len(parts) == 4:
                fam, style, fmt, cs = parts
                ok = fam == "Corpus Test" and style == "Regular" and fmt == "TrueType" and "1f170" in cs and "c4" in cs
            else:
                ok = False
            report("OK" if ok else "DIFF", f"fc-query {iid}", (r.stdout or r.stderr).strip()[:120])
    if have("xmllint"):
        r = subprocess.run(["xmllint", "--noout", path("v01-svg-icon")],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        report("OK" if r.returncode == 0 else "DIFF", "xmllint v01 well-formed", r.stderr.strip()[:120])
    if have("gzip"):
        r = subprocess.run(["gzip", "-t", path("v02-svgz")],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        r2 = subprocess.run(["gzip", "-dc", path("v02-svgz")], capture_output=True)
        with open(path("v01-svg-icon"), "rb") as f:
            svg_raw = f.read()
        ok = r.returncode == 0 and r2.stdout == svg_raw
        report("OK" if ok else "DIFF", "gzip -t and -d v02")
        pak = BY["k01-pak-v5"]
        with open(path("k01-pak-v5"), "rb") as f:
            d = f.read()
        res = next(x for x in pak["resources"] if x["kind"] == "gzip")
        off = d.index(b"\x1f\x8b")
        r3 = subprocess.run(["gzip", "-dc"], input=d[off:off + res["bytes"]], capture_output=True)
        report("OK" if sha(r3.stdout) == res["inflated_sha256"] else "DIFF", "gzip -d the compressed .pak resource")
    if have("file"):
        want = {"g01-rgba-filters": "PNG image data, 32 x 32, 8-bit/color RGBA", "g04-adam7-rgb": "interlaced",
                "i01-multi-size-ico": "MS Windows icon resource - 3 icons", "w01-webp-lossless": "Web/P image",
                "v01-svg-icon": "SVG Scalable Vector Graphics image", "f01-ttf": "TrueType Font data",
                "f02-woff": "Web Open Font Format"}
        for iid, s in want.items():
            r = subprocess.run(["file", "-b", path(iid)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            report("OK" if s in r.stdout else "DIFF", f"file {iid}", r.stdout.strip()[:100])


def main() -> int:
    pillow_checks()
    magick_checks()
    ffmpeg_checks()
    tool_checks()
    count = {k: sum(1 for r in results if r.startswith(k)) for k in ("OK", "KNOWN", "DIFF", "SKIP")}
    print(f"{len(results)} checks: " + ", ".join(f"{v} {k}" for k, v in count.items()))
    return 1 if count["DIFF"] else 0


if __name__ == "__main__":
    sys.exit(main())
