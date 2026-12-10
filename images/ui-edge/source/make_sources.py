#!/usr/bin/env python3
"""
make_sources.py: write the hand-specified images, icons, resource packs and fonts of the ui-edge
corpus to source/spec.json.

spec.json is what every file is written from, and the ground truth: the pixels of every image (as a
formula, so a reader's output can be compared pixel for pixel), the chunks and metadata each file
carries, the resources in each pack, and every glyph outline and character mapping of the font.

Usage:  python3 source/make_sources.py   (rewrites source/spec.json)

Pixel formulas (x, y from 0 at the top left; w, h the size; integer arithmetic only):
  "badge"   RGBA: r = 255*x//(w-1), g = 255*y//(h-1), b = 96 + 64*((x//4 + y//4) % 2), and with
            d = (2x+1-w)^2 + (2y+1-h)^2 and R = w//2 - 1: a = 255 where d <= (2R)^2, 128 where
            d <= (2R+2)^2, else 0 (and then r = g = b = 0)
  "stripes" palette index (x//3 + y//2) % 16
  "ramp16"  16-bit grey (x*4099 + y*257*13) % 65536 (its RGBA8 form takes the high byte)
  "rgbmix"  RGB: ((x*37 + y*11) % 256, (x*7 + y*53) % 256, (x*y*5) % 256)
  "gray_a"  grey and alpha: (x*25 + y) % 256, 255 - (y*25) % 256
  "icon8"   RGBA from the 16-entry "palette8" at index 1 + (x//4 + 3*(y//4)) % 15 inside the badge circle
            (radius w//2 - 1), and (0, 0, 0, 0) outside it, so it fits an 8-bit BMP with an AND mask
  "checker" RGBA: (255, 255, 255, 255) where (x + y) is even, (0, 0, 0, 0) where it is odd
Every RGBA formula gives (0, 0, 0, 0) wherever alpha is 0, so all formats agree on hidden pixels.
Content is synthetic; the texts are made up.
"""

from __future__ import annotations

import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
T0 = 1767323046  # 2026-01-02T03:04:06Z

SVG = """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"
     width="48" height="48" viewBox="0 0 24 24" preserveAspectRatio="xMidYMid meet" role="img"
     aria-labelledby="title">
  <title id="title">TitaniumOS settings icon (corpus sample)</title>
  <desc>Gear with a gradient — Zahnrad, 歯車. Synthetic, made for file-corpus.</desc>
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#1a73e8"/>
      <stop offset="100%" stop-color="#34a853" stop-opacity=".8"/>
    </linearGradient>
    <style><![CDATA[
      .ring { fill: none; stroke: url(#g); stroke-width: 2.5 }
      @media (prefers-color-scheme: dark) { .hub { fill: #e8eaed } }
    ]]></style>
    <symbol id="tooth" viewBox="0 0 2 4"><path d="M0 0h2v4H0z"/></symbol>
  </defs>
  <circle class="ring" cx="12" cy="12" r="7"/>
  <path class="hub" fill="#5f6368" d="M12 9a3 3 0 1 0 0 6 3 3 0 1 0 0-6zm0 1.5A1.5 1.5 0 1 1 12 13.5 1.5 1.5 0 0 1 12 10.5z"/>
  <use href="#tooth" x="11" y="1" width="2" height="4"/>
  <use xlink:href="#tooth" x="11" y="19" width="2" height="4"/>
  <use href="#tooth" x="11" y="19" width="2" height="4" transform="rotate(90 12 12)"/>
  <use href="#tooth" x="11" y="1" width="2" height="4" transform="rotate(90,12,12)"/>
  <text x="12" y="23.5" font-size="2" text-anchor="middle" xml:space="preserve">Ti  ⚙</text>
</svg>
"""

FONT_GLYPHS = [
    # name, advance, left side bearing comes from the outline, contours: lists of (x, y, on_curve)
    {"name": ".notdef", "advance": 500, "contours": [
        [[50, 0, 1], [50, 700, 1], [450, 700, 1], [450, 0, 1]],
        [[100, 50, 1], [400, 50, 1], [400, 650, 1], [100, 650, 1]]]},
    {"name": "space", "advance": 250, "contours": []},
    {"name": "A", "advance": 600, "contours": [
        [[20, 0, 1], [260, 700, 1], [340, 700, 1], [580, 0, 1], [490, 0, 1], [430, 180, 1], [170, 180, 1],
         [110, 0, 1]],
        [[200, 260, 1], [400, 260, 1], [300, 580, 1]]]},
    {"name": "o", "advance": 560, "contours": [
        [[280, -10, 1], [130, -10, 0], [40, 110, 0], [40, 250, 1], [40, 390, 0], [130, 510, 0], [280, 510, 1],
         [430, 510, 0], [520, 390, 0], [520, 250, 1], [520, 110, 0], [430, -10, 0]],
        [[280, 70, 1], [350, 70, 0], [430, 150, 0], [430, 250, 1], [430, 350, 0], [350, 430, 0], [280, 430, 1],
         [210, 430, 0], [130, 350, 0], [130, 250, 1], [130, 150, 0], [210, 70, 0]]]},
    {"name": "dieresis", "advance": 400, "contours": [
        [[80, 780, 1], [80, 880, 1], [170, 880, 1], [170, 780, 1]],
        [[230, 780, 1], [230, 880, 1], [320, 880, 1], [320, 780, 1]]]},
    {"name": "Adieresis", "advance": 600, "components": [["A", 0, 0], ["dieresis", 100, 0]]},
]

SPEC = {
    "t0": T0,
    "images": {
        "badge32": {"formula": "badge", "w": 32, "h": 32},
        "badge16": {"formula": "badge", "w": 16, "h": 16},
        "badge256": {"formula": "badge", "w": 256, "h": 256},
        "stripes": {"formula": "stripes", "w": 24, "h": 16},
        "ramp16": {"formula": "ramp16", "w": 16, "h": 16},
        "rgbmix": {"formula": "rgbmix", "w": 13, "h": 11},
        "gray_a": {"formula": "gray_a", "w": 10, "h": 10},
        "icon8": {"formula": "icon8", "w": 32, "h": 32},
        "checker8": {"formula": "checker", "w": 8, "h": 8},
    },
    "palette8": [[0, 0, 0]] + [[(k * 53) % 256, (k * 97 + 40) % 256, (200 - k * 11) % 256] for k in range(1, 16)],
    "palette": [[(k * 17) % 256, (255 - k * 13) % 256, (k * 71) % 256] for k in range(16)],
    "palette_alpha": [0, 64, 128, 192],
    "items": [
        {"id": "g01-rgba-filters", "kind": "png", "file": "png/g01-rgba-filters.png", "image": "badge32",
         "color": "rgba8", "filters": "cycle",
         "text": [["tEXt", "Software", "file-corpus build_corpus.py"],
                  ["zTXt", "Comment", "Every row uses the next filter type: None, Sub, Up, Average, Paeth."],
                  ["iTXt", "Title", "TitaniumOS アイコン (corpus sample)", "ja", "タイトル", True]],
         "covers": ["PNG RGBA, 8 bits per channel, all five row filters in turn (None, Sub, Up, Average, Paeth)",
                    "gAMA, sRGB, pHYs (2835 pixels per metre), tIME", "tEXt, zTXt (compressed) and iTXt (UTF-8, "
                    "compressed, language tag and translated keyword)"]},
        {"id": "g02-palette-4bit-trns", "kind": "png", "file": "png/g02-palette-4bit-trns.png", "image": "stripes",
         "color": "palette4",
         "covers": ["PNG palette image (colour type 3) at 4 bits per pixel, rows not a whole number of bytes",
                    "PLTE with 16 entries and a shorter tRNS (4 alphas; the rest opaque)"]},
        {"id": "g03-gray16", "kind": "png", "file": "png/g03-gray16.png", "image": "ramp16", "color": "gray16",
         "covers": ["PNG greyscale at 16 bits per sample, big-endian samples, a sBIT chunk (12 significant bits)"]},
        {"id": "g04-adam7-rgb", "kind": "png", "file": "png/g04-adam7-rgb.png", "image": "rgbmix", "color": "rgb8",
         "interlace": True,
         "covers": ["PNG Adam7 interlacing on a 13 x 11 image (every pass non-empty, each pass filtered on its "
                    "own)", "RGB 8 bits per channel"]},
        {"id": "g05-apng", "kind": "png", "file": "png/g05-apng.png", "image": "badge16", "color": "rgba8",
         "apng": {"plays": 0, "frame1_delay": [1, 2], "frame2": {"image": "checker8", "x": 4, "y": 4, "delay": [1, 2],
                                                                  "blend": 1, "dispose": 0}},
         "covers": ["APNG: acTL, an fcTL before IDAT so the default image is frame 1, a second frame in fdAT with "
                    "its own sequence numbers, a sub-rectangle with blend OVER (opaque or clear pixels only, so "
                    "the result is exact), infinite plays", "readers without APNG show the first frame only"]},
        {"id": "g06-gray-alpha-split-idat", "kind": "png", "file": "png/g06-gray-alpha-split-idat.png",
         "image": "gray_a", "color": "graya8", "idat_split": 7,
         "covers": ["PNG grey with alpha (colour type 4)", "the zlib stream split over many 7-byte IDAT chunks"]},
        {"id": "i01-multi-size-ico", "kind": "ico", "file": "ico/i01-app.ico",
         "entries": [{"image": "badge16", "encoding": "bmp32"}, {"image": "icon8", "encoding": "bmp8"},
                     {"image": "badge256", "encoding": "png"}],
         "covers": ["ICO with three images: 16 x 16 32-bit BMP (BGRA, bottom-up, with an AND mask), 32 x 32 8-bit "
                    "palette BMP whose transparency is the AND mask, 256 x 256 stored as PNG (size bytes 0)",
                    "BMP entries with BITMAPINFOHEADER height doubled for the mask, rows padded to 4 bytes"]},
        {"id": "v01-svg-icon", "kind": "svg", "file": "svg/v01-settings.svg", "svg": SVG,
         "covers": ["SVG 1.1/2 icon: width/height and a different viewBox, title and desc with non-ASCII, a "
                    "gradient, CSS in CDATA with a media query, symbol and use with both href and xlink:href, "
                    "transforms with comma and space separators, path data with implicit and relative commands "
                    "and arcs, xml:space text"]},
        {"id": "v02-svgz", "kind": "svgz", "file": "svg/v02-settings.svgz", "of": "v01-svg-icon",
         "covers": ["the same SVG gzip-compressed (.svgz), gzip header with a file name and mtime 0"]},
        {"id": "w01-webp-lossless", "kind": "webp", "file": "webp/w01-badge-lossless.webp", "image": "badge32",
         "covers": ["WebP lossless (VP8L) in a simple RIFF container: no transforms, no colour cache, a normal "
                    "Huffman code per channel written with the code-length code and its repeat codes, a simple "
                    "one-symbol code for distances"]},
        {"id": "w02-webp-extended", "kind": "webp", "file": "webp/w02-badge-extended.webp", "image": "badge32",
         "extended": True,
         "covers": ["WebP extended format: VP8X with the alpha, EXIF and XMP flags and the canvas size, then "
                    "VP8L, EXIF and XMP chunks; an odd-length chunk with its pad byte"]},
        {"id": "k01-pak-v5", "kind": "pak", "file": "pak/k01-resources-v5.pak", "version": 5,
         "covers": ["Chromium DataPack version 5 (.pak) as Chrome and ChromeOS ship UI resources: header with "
                    "encoding UTF-8, resource table with a sentinel entry, an alias table",
                    "resources: HTML, JSON, a PNG (g01), a gzip-compressed text resource, an empty resource, "
                    "and an alias to the JSON"]},
        {"id": "k02-pak-v4", "kind": "pak", "file": "pak/k02-resources-v4.pak", "version": 4,
         "covers": ["Chromium DataPack version 4 (older Chrome): 32-bit resource count, one-byte encoding, no "
                    "alias table (the alias is written as a second copy of the JSON)"]},
        {"id": "f01-ttf", "kind": "ttf", "file": "font/f01-CorpusTest-Regular.ttf",
         "family": "Corpus Test", "style": "Regular", "version": "Version 1.000",
         "cmap": {"0x20": "space", "0x41": "A", "0x6F": "o", "0xA8": "dieresis", "0xC4": "Adieresis",
                  "0x1F170": "A"},
         "covers": ["TrueType font: head, hhea, maxp 1.0, OS/2 v4, hmtx, cmap (format 4 and format 12 for a "
                    "character outside the BMP), loca (short), glyf, name (Windows Unicode names), post 3.0",
                    "glyphs with straight and quadratic (off-curve) contours, implied on-curve points, a glyph "
                    "with no contours, a composite glyph (A plus dieresis, with an offset)",
                    "table checksums and head.checkSumAdjustment"]},
        {"id": "f02-woff", "kind": "woff", "file": "font/f02-CorpusTest-Regular.woff", "of": "f01-ttf",
         "covers": ["WOFF 1.0 of f01: tables zlib-compressed where that is smaller and stored otherwise, the "
                    "original table checksums, a zlib-compressed extended metadata block and a private data "
                    "block, each 4-byte aligned"]},
    ],
    "pak_resources": [
        {"id": 100, "kind": "html", "text": "<!doctype html><title>corpus</title><p>TitaniumOS settings</p>\n"},
        {"id": 101, "kind": "json", "text": "{\"locale\": \"fr-CA\", \"strings\": {\"ok\": \"D’accord\"}}\n"},
        {"id": 102, "kind": "png", "of": "g01-rgba-filters"},
        {"id": 103, "kind": "gzip", "text": "compressed resource: Chromium stores these gzip'd and the loader "
                                           "inflates them. " * 4},
        {"id": 104, "kind": "empty", "text": ""},
    ],
    "pak_aliases": [[200, 101]],
    "font_glyphs": FONT_GLYPHS,
}


def main() -> None:
    path = os.path.join(HERE, "spec.json")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(SPEC, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
