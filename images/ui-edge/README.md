# UI images, icons, resource packs and fonts: edge cases with known pixels

15 files (160 KB) in the formats a browser-based OS shell and a desktop app put on screen: **PNG**
(every row filter, 4-bit palette with `tRNS`, 16-bit grey, Adam7, grey with alpha over many
`IDAT` chunks, text chunks), **APNG**, a multi-size Windows **ICO** (32-bit BMP, 8-bit BMP with an
AND mask, PNG), **SVG** and **SVGZ**, **WebP** lossless in the simple and extended containers, the
**Chromium DataPack** (`.pak`) in versions 5 and 4, a **TrueType** font and its **WOFF**. They were
chosen from what [TitaniumOS](https://titaniumos.org) ships in its Chromium-based UI (`.pak`
resource bundles, PNG and SVG icons, WebP, web fonts) and what
[guap-ai](https://github.com/adpaolucci/guap-ai)'s Windows tooling and web front ends carry (ICO,
PNG, SVG, WOFF).

`manifest.json` records what every file is meant to show, so a reader can be checked against it:
the size and the SHA-256 of the decoded pixels as 8-bit RGBA (and of the 16-bit samples for `g03`),
the chunks in order, the row filters used, the text chunks, the APNG frame controls and the canvas
after frame 2, each icon entry's encoding and pixels, the WebP chunks and VP8X flags, every `.pak`
resource with its hash, and for the font every glyph outline, bounding box, advance, character
mapping, name and table checksum. Pixels come from integer formulas written in
`source/make_sources.py`, so the expected image can be recomputed without any decoder.

## Source and licence

- **Content:** synthetic, written for this corpus in `source/make_sources.py`: formula images, a
  made-up gear icon, a 6-glyph test font ("Corpus Test") and short made-up texts.
- **Licence:** MIT, as the rest of this repository, the font included.

## What the files exercise

### PNG and APNG (`formats/png/`)

| File | Covers |
| --- | --- |
| `g01-rgba-filters.png` | RGBA 8-bit, 32 x 32, row filters None, Sub, Up, Average, Paeth in turn; `gAMA`, `sRGB`, `pHYs`, `tIME`; `tEXt`, `zTXt` (compressed) and `iTXt` (UTF-8, compressed, language tag `ja`, translated keyword) |
| `g02-palette-4bit-trns.png` | palette (colour type 3) at 4 bits per pixel, so rows end mid-byte; 16-entry `PLTE` and a 4-entry `tRNS` (the rest opaque) |
| `g03-gray16.png` | 16-bit greyscale, big-endian samples, `sBIT` of 12 |
| `g04-adam7-rgb.png` | Adam7 interlacing on 13 x 11 (all seven passes non-empty, each filtered on its own), RGB 8-bit |
| `g05-apng.png` | APNG: `acTL`, an `fcTL` before `IDAT` so the default image is frame 1, a second 8 x 8 frame at (4, 4) in `fdAT` with its own sequence numbers, blend OVER with only opaque or clear pixels (so the result is exact), infinite plays |
| `g06-gray-alpha-split-idat.png` | grey with alpha (colour type 4); the zlib stream split over 7-byte `IDAT` chunks |

### Icons, SVG and WebP (`formats/ico/`, `formats/svg/`, `formats/webp/`)

| File | Covers |
| --- | --- |
| `i01-app.ico` | three images: 16 x 16 32-bit BMP (BGRA, bottom-up, AND mask agreeing with alpha), 32 x 32 8-bit palette BMP whose transparency is only the AND mask, 256 x 256 stored as PNG (size bytes 0); `BITMAPINFOHEADER` with the height doubled for the mask, rows padded to 4 bytes |
| `v01-settings.svg` | width/height and a different `viewBox`, `title` and `desc` with non-ASCII, a gradient, CSS in CDATA with a media query, `symbol` and `use` with both `href` and `xlink:href`, transforms with comma and space separators, path data with implicit and relative commands and arcs, `xml:space` text |
| `v02-settings.svgz` | `v01` gzip-compressed, with a file name in the gzip header and mtime 0 |
| `w01-badge-lossless.webp` | WebP lossless (VP8L) in the simple container: no transforms, no colour cache, a normal prefix code per channel written with the code-length code, its repeat code and `max_symbol`, a one-symbol simple code for distances |
| `w02-badge-extended.webp` | the extended container: `VP8X` with the alpha, EXIF and XMP flags and the canvas size, then `VP8L`, `EXIF` and `XMP ` chunks; an odd-length chunk with its pad byte |

### Resource packs and fonts (`formats/pak/`, `formats/font/`)

| File | Covers |
| --- | --- |
| `k01-resources-v5.pak` | Chromium DataPack version 5 as Chrome and ChromeOS ship UI resources: header with UTF-8 encoding, resource table with its sentinel, alias table; resources: HTML, JSON with non-ASCII, a PNG (`g01`), a gzip-compressed text, an empty resource, and an alias to the JSON |
| `k02-resources-v4.pak` | DataPack version 4 (older Chrome): 32-bit resource count, one-byte encoding, no alias table (the alias is a second copy) |
| `f01-CorpusTest-Regular.ttf` | TrueType with `head`, `hhea`, `maxp` 1.0, `OS/2` v4, `hmtx`, `cmap` (format 4, and format 12 for U+1F170 outside the BMP), short `loca`, `glyf`, `name` (Windows Unicode and one Macintosh Roman record), `post` 3.0; glyphs with straight and quadratic contours and implied on-curve points, a glyph with no contours, a composite (A plus dieresis, offset); table checksums and `checkSumAdjustment` |
| `f02-CorpusTest-Regular.woff` | WOFF 1.0 of `f01`: tables zlib-compressed where smaller and stored where not (`hmtx`, `loca`), original checksums, a compressed extended-metadata block and a private data block, 4-byte aligned |

**Not covered yet:** PNG with `iCCP`, `cICP`, `eXIf`, a CRC error or a truncated stream; APNG
dispose PREVIOUS and BACKGROUND; ICO with 1- and 4-bit BMPs and CUR hotspots; SVG with `<image>`,
external references, scripts, fonts or `foreignObject`; WebP lossy (VP8), lossless transforms
(predictor, colour, subtract-green, colour indexing), colour cache, backward references,
animation, ICC; JPEG, GIF, AVIF, HEIC and JPEG XL; `.pak` with Brotli resources or version 5 with
UTF-16; CFF/OpenType outlines, variable fonts, TrueType hinting instructions, `kern`/`GPOS`/`GSUB`,
colour fonts, WOFF2, font collections (`.ttc`). Additions are welcome: append a case to
`source/make_sources.py`.

## Formats

| Path in `formats/` | Format | How it was produced | Independent of the tool under test |
| --- | --- | --- | --- |
| `png/` | PNG, APNG | `build_corpus.py`, from the PNG specification (3rd edition, with APNG) | **spec-built** (no libpng) |
| `ico/` | ICO, BMP | `build_corpus.py`, from Microsoft's icon and DIB documentation | **spec-built** |
| `svg/` | SVG, gzip | written as text in `source/make_sources.py`; gzip by `build_corpus.py` (RFC 1952) | hand-written |
| `webp/` | WebP (VP8L) | `build_corpus.py`, from RFC 9649 | **spec-built** (no libwebp) |
| `pak/` | Chromium DataPack | `build_corpus.py`, from Chromium's `ui/base/resource/data_pack.cc` layout | **spec-built** (no grit) |
| `font/` | TrueType, WOFF 1.0 | `build_corpus.py`, from OpenType 1.9 and the W3C WOFF 1.0 recommendation | **spec-built** (no fontTools) |

Deflate is the script's own (fixed Huffman codes, LZ77), so every file is byte-identical on every
platform and Python version.

## Files

- `manifest.json`: counts per kind, then one entry per file: `id`, `kind`, `file`, `covers`, `bytes`,
  `sha256` and the details above.
- `source/make_sources.py`: the images (as formulas), the SVG text, the resources and the glyphs as
  Python data; writes `source/spec.json`. To add a case, append it there and run
  `python3 source/make_sources.py && python3 build_corpus.py && python3 verify_corpus.py`.
- `build_corpus.py`: rebuilds `formats/` and `manifest.json` from `source/spec.json` (Python 3.12+,
  standard library only).
- `verify_corpus.py`: reads every file back with its own readers, sharing no code with the builder,
  and compares decoded pixels with the formulas: PNG (CRCs, unfiltering, Adam7, palettes, text
  chunks), APNG compositing, ICO/BMP, SVG (ElementTree) and SVGZ, a VP8L decoder for the subset
  written here, DataPack v4 and v5, TrueType (checksums, glyph outlines, composites, cmap 4 and 12,
  metrics, names) and WOFF. Prints `ALL OK` in about a second.
- `crosscheck_tools.py`: optional, not run in CI. Decodes the files with Pillow, ImageMagick and
  ffmpeg, renders the font with FreeType and queries it with fontconfig, and checks the SVG and gzip
  files with xmllint and gzip.

## How it was generated

1. Wrote the images, texts, resources and glyphs as data in `source/make_sources.py`.
2. Wrote each format from its specification in `build_corpus.py`.
3. Wrote the verifier, then flipped random bits in the non-zero bytes of every file (with the file
   hash check bypassed, so only the readers could notice): 5,400 flips over three seeds. All were
   caught except 5 in the WebP code-length sections that re-parse into the same code (every length
   there is 8, so a shifted token boundary can still yield 256 lengths of 8 in the same bits).
4. Cross-checked (December 2026), with `crosscheck_tools.py`: Pillow 13 (libpng, libwebp), ImageMagick
   6.9 and ffmpeg 6.1 decode every PNG, APNG frame and WebP to exactly the expected RGBA; Pillow and
   ImageMagick decode all three icon entries exactly; Pillow reads `g03`'s 16-bit samples exactly;
   FreeType renders A, o, the composite and U+1F170 (through cmap format 12) with ink boxes equal to
   the glyph bounding boxes, from both the TTF and the WOFF, with the expected advances; fc-query
   reads the family, style and character set from both; xmllint and gzip accept the SVG files;
   `file` names each format. Not available where this was built: a browser (SVG rendering, loading
   the `.pak` files in Chrome), dwebp, pngcheck, ttx and ots-sanitise.
5. Built with Python 3.12 and 3.13 and compared hashes: identical.

## Reader behaviour it shows

- **ffmpeg and APNG timing:** asked for raw frames, ffmpeg duplicates frame 1 to fill its half-second
  delay at the output frame rate, so "frame 2" of its output is frame 1 again; `-fps_mode
  passthrough` gives the two real frames.
- **16-bit PNG in Pillow:** `g03` opens in mode `I;16` with little-endian samples in memory;
  `convert("RGBA")` clips values over 255 instead of taking the high byte, so 8-bit views of 16-bit
  images differ between libraries. The manifest gives the 16-bit samples for that reason.
- **Pillow's `getbbox` for text** returns the pen origin to the advance, not the ink box; measure ink
  by rendering (as `crosscheck_tools.py` does).
