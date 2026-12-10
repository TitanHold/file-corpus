# Archives and compressed streams: edge cases with known content

58 archives and compressed files that exercise the parts of each format readers get wrong:
**ZIP** (17), **tar** (16), **cpio** (3), **7z** (4) and single-stream **gzip**, **bzip2**,
**xz**, **LZMA**, Unix **compress** (`.Z`) and **Zstandard** (18). `manifest.json` records
what every archive is meant to hold: each entry's path (or raw name bytes), type, size,
SHA-256, mode, modification time, link target, device numbers and format details (zip method,
encryption, comments, sparse map, pax records), and for compressed streams what they
decompress to. To test a reader or extractor, open a file and compare what you got with its
manifest entry. Archives nested inside archives have their own manifest entries, recursively.

Everything under `formats/` was written by `build_corpus.py` from `source/spec.json`, from the
published specifications, without zip, tar, 7-Zip or any other archiver. Rebuilding gives the
same bytes (see [Files](#files) for the one caveat about bzip2 and xz).

## Source and licence

- **Content:** synthetic, written for this corpus in `source/make_sources.py`. File contents
  are short texts, generated pseudo-English and byte patterns; nothing is copied from elsewhere.
- **Licence:** MIT, as the rest of this repository.

## What the files exercise

### ZIP (`zip/`)

| File | Covers |
| --- | --- |
| `z01-basic.zip` | stored and deflated entries; explicit directory entries; Unix modes 0755/0600 in external attributes; CRLF content kept as is |
| `z02-utf8-names.zip` | UTF-8 names with general purpose bit 11 (EFS); NFC and NFD spellings of `café.txt` as two entries; CJK, Greek, Cyrillic, Hebrew, Arabic, 4-byte emoji |
| `z03-cp437-names.zip` | non-ASCII names in IBM code page 437 with bit 11 clear, the encoding a reader must assume then |
| `z04-unicode-path-extra.zip` | Info-ZIP Unicode Path extra field (0x7075) with the real UTF-8 name; the header name is a lossy cp437 fallback (`???.txt`) that a reader ignoring 0x7075 shows instead |
| `z05-empty-archive.zip` | no entries: only the 22-byte end of central directory record |
| `z06-empty-entries.zip` | zero-length stored file; zero-length deflated file (a 2-byte deflate stream); an empty directory entry; a file whose parent directory has no entry |
| `z07-symlinks-and-attrs.zip` | Unix symlinks (S_IFLNK in the external attributes, target as data), dangling and to a directory; entries "made on Windows" (version made by 0) with read-only, hidden and archive attributes; setuid + sticky mode |
| `z08-zip64-small.zip` | Zip64 extra fields in local and central headers of small entries, 0xFFFFFFFF placeholders, Zip64 end of central directory record and locator, 0xFFFF counts in the classic record (what streaming writers emit) |
| `z09-data-descriptors.zip` | bit 3: CRC and sizes zero in the local header and after the data, with and without the optional 0x08074b50 signature; a stored entry with a descriptor (a streaming reader can't find its end) |
| `z10-comments-and-extras.zip` | multi-line UTF-8 archive comment; an entry comment; extended timestamp (0x5455) holding a 1975 time a DOS date can't (DOS field says 1980-01-01) and an odd second the DOS field rounds; NTFS times (0x000a); an unknown extra field (0xCAFE) |
| `z11-nested.zip` | a zip in a zip in a zip; a tar and a tar.gz inside a zip |
| `z12-sfx-prefix.zip` | 4 KiB of other bytes before the first local header, as in a self-extractor; offsets count from the start of the file |
| `z13-zipcrypto.zip` | traditional PKWARE encryption, password `corpus`: one stored and one deflated encrypted entry next to a plain one |
| `z14-duplicate-names.zip` | the same name twice with different content; `a/b` and `a\b`; a file and a directory both called `same` |
| `z15-unsafe-paths.zip` | "zip slip" fixtures: `../` traversal, traversal after a normal component, an absolute path, a symlink to `/etc` and a file written through it. Contents are harmless text |
| `z16-bzip2-lzma-methods.zip` | method 12 (bzip2) and 14 (LZMA, with its version/properties prefix and EOS flag) next to 0 and 8 |
| `z17-high-ratio.zip` | 8 MiB of zero bytes in 52 KiB, for size and ratio limits |

### tar (`tar/`)

| File | Covers |
| --- | --- |
| `t01-ustar-basic.tar` | POSIX ustar: directories, files, an empty file, modes 0755/0600, owner names, 10240-byte record padding |
| `t02-v7.tar` | Version 7 headers: no magic, no owner names, type flag NUL, directories marked only by a trailing `/` |
| `t03-ustar-prefix.tar` | the ustar prefix field (paths up to 255 bytes split at a `/`); a name of exactly 100 bytes with no terminating NUL |
| `t04-gnu-longnames.tar` | GNU `././@LongLink` entries for long names (`L`) and link targets (`K`); names with leading/trailing spaces, trailing dot, colon, backslash, `? * \| < > "`, tab, newline, `CON`, `nul.txt`, `Case.txt` + `case.txt`, a 255-byte component and a 300-character path |
| `t05-pax-unicode.tar` | pax `x` headers: UTF-8 path and linkpath, fractional mtime, uid/gid above the octal limit, a 40-byte uname, a `SCHILY.xattr` record |
| `t06-pax-global.tar` | a pax global header (`g`) that alone dates `first.txt` (its own mtime field is 0) and an `x` header that overrides it |
| `t07-links.tar` | symlinks to a file, to a directory, dangling and relative with `..`; a hard link |
| `t08-special-files.tar` | FIFO, character device 1,3, block device 7,0, contiguous file (type `7`) |
| `t09-gnu-sparse.tar` | old GNU sparse (type `S`): 16 MiB file, six data chunks of which two sit in an extension block, a chunk starting mid-block |
| `t10-pax-sparse-1-0.tar` | GNU sparse 1.0 in pax records, map at the start of the data, file ending in a hole |
| `t11-base256-numbers.tar` | GNU base-256 numbers: a negative mtime (1969-07-20) and uid 3,000,000,000 |
| `t12-empty.tar` | an empty archive: one record of zero blocks |
| `t13-no-end-marker.tar` | no end-of-archive blocks: the file stops after the last entry's data |
| `t14-unsafe-paths.tar` | "tar slip" fixtures, as in z15 |
| `t15-nested.tar` | a zip, a tar.gz and a tar inside a tar, and a tar inside that tar |
| `t16-raw-8bit-names.tar` | names as raw bytes without pax: one UTF-8, one Latin-1 (`caf\xe9.txt`, not valid UTF-8). The manifest gives that one as `path_bytes_hex`; its `path` is only a label |

### cpio (`cpio/`) and 7z (`7z/`)

| File | Covers |
| --- | --- |
| `c01-newc.cpio` | SVR4 newc (070701): 4-byte alignment, three hard links sharing an inode with the data on the last one only, symlink, directories, `TRAILER!!!`, 512-byte padding |
| `c02-odc.cpio` | POSIX odc (070707): octal fields, no alignment, every hard link carries the data |
| `c03-newc-crc.cpio` | newc "crc" variant (070702) whose check field is the byte sum of the data; UTF-8 names |
| `s01-copy.7z` | Copy coder, plain header, empty files and an empty directory (kEmptyStream/kEmptyFile), FILETIME mtimes, attributes with the Unix mode in the high 16 bits (0x8000) |
| `s02-lzma2-unicode.7z` | solid LZMA2; UTF-16LE names including the NFC/NFD pair, RTL scripts, surrogate pairs and the odd names of t04 |
| `s03-encoded-header.7z` | an LZMA2-compressed header (kEncodedHeader), as 7-Zip writes by default |
| `s04-empty.7z` | no files: only the 32-byte signature header |

### Compressed streams (`compressed/`)

| File | Covers |
| --- | --- |
| `t01-ustar-basic.tar.{gz,bz2,xz,lzma,Z,zst}` | t01 in each compressor; the manifest's `payload` holds t01's entries |
| `g01-header-fields.txt.gz` | FNAME in Latin-1, FCOMMENT, FEXTRA with two subfields, FHCRC, OS byte 11 |
| `g02-multi-member.txt.gz` | three members; a reader that stops after the first loses data |
| `g03-empty.gz` | gzip of nothing |
| `g04-stored-blocks.bin.gz` | an empty stored block, two stored blocks (65,535 + 4,465 bytes), then a fixed-Huffman block |
| `g05-trailing-zeros.txt.gz` | 512 zero bytes after the member, as on tape |
| `b01-multi-stream.txt.bz2`, `b02-empty.bz2` | two bzip2 streams back to back; bzip2 of nothing |
| `x01-sha256.txt.xz`, `x02-multi-stream-padding.txt.xz`, `x03-empty.xz` | SHA-256 check; two streams (CRC32, then no check) with 8 bytes of stream padding; xz of nothing |
| `Z01-clear-code.txt.Z` | 12-bit maximum code width; the table fills, so CLEAR codes restart it; code width 9 to 12 bits with compress's group padding at each change |
| `zs01-frames.txt.zst` | three frames: raw and RLE blocks with a checksum, a skippable frame, a frame with a window descriptor and no content size ending in an empty block |

**Not covered yet:** Zstandard and Brotli frames with compressed (entropy-coded) blocks, deflate
with dynamic Huffman blocks, 7z with BCJ/PPMd/AES or several folders, ZIP AES encryption
(WinZip AE-1/2), split and multi-volume archives, ZIP files over 4 GiB, tar files with
POSIX ACLs, `ar`, ISO 9660, CAB. Additions are welcome: append a case to
`source/make_sources.py`.

## Formats

| Path in `formats/` | Format | How it was produced | Independent of any archiver |
| --- | --- | --- | --- |
| `zip/` | ZIP, PKWARE APPNOTE 6.3.10 | headers, central directory and ZipCrypto written by `build_corpus.py`; deflate by its own encoder; bzip2 and LZMA entries by `bz2`/`lzma` | **spec-built** |
| `tar/` | POSIX.1-1988 ustar, POSIX.1-2001 pax, GNU tar format, V7 | headers written by `build_corpus.py` (not `tarfile`) | **spec-built** |
| `cpio/` | SVR4 newc/crc, POSIX.1 odc | written by `build_corpus.py` | **spec-built** |
| `7z/` | 7z (7-Zip's `7zFormat.txt`) | headers by `build_corpus.py`; LZMA2 data by `lzma` (raw LZMA2) | **spec-built** |
| `compressed/*.gz` | gzip, RFC 1952 / deflate, RFC 1951 | header and deflate (fixed Huffman codes with LZ77 matches) by `build_corpus.py` | **spec-built** |
| `compressed/*.bz2`, `*.xz`, `*.lzma` | bzip2, xz, LZMA alone | `bz2` and `lzma` modules (libbzip2, liblzma) | yes |
| `compressed/*.Z` | Unix compress (LZW) | encoder in `build_corpus.py` | **spec-built** |
| `compressed/*.zst` | Zstandard, RFC 8878 | frames, raw/RLE blocks and XXH64 by `build_corpus.py` | **spec-built** |

These formats are all published, so writing them from the specification is legitimate. They
are labelled spec-built because no archiver wrote them. Real archivers make choices these files
don't (Info-ZIP's extra fields, GNU tar's PaxHeaders naming, 7-Zip's file ordering and
attributes), so archives saved by those programs are still worth adding next to these.

## Not included, and why

| Format | Why | What it needs |
| --- | --- | --- |
| RAR 4/5 | only WinRAR (proprietary) writes it; the format is documented but RAR compression is licensed | WinRAR: *Add to archive › RAR* |
| ZIP with AES (WinZip AE-x), 7z with AES | needs AES, which the standard library lacks; faking the cipher would make the file wrong | 7-Zip: *Add to archive › Encryption: AES-256* |
| Zstandard/Brotli/deflate with entropy-coded blocks of our own | writing an FSE/Huffman encoder honestly is a project of its own; the frames here use raw and RLE blocks | `zstd -19 file`, `brotli file` |
| `.cab`, `.lzh`, `.arj`, StuffIt, `.dmg` | proprietary or legacy writers only | the vendor tool |

Producing any of these with an extractor under test would make the corpus agree with that
extractor by construction.

## Files

- `manifest.json`: counts per format, then per archive: `id`, `file`, `format`, `covers`,
  format options (`tar_format`, `cpio_format`, `coder`, `zip64`, `utf8_flag`, `password`,
  ...), `byte_exact` with `bytes` and `sha256` of the file where they don't depend on a
  library, and `entries` in archive order. Each entry has `path` (directories end in `/`;
  tar, cpio and 7z store them without it), `type` (file, dir, symlink, hardlink, fifo,
  chardev, blockdev), `mode`, `mtime` (Unix seconds), and as applicable `size` and `sha256` of
  the content, `target`, `dev`, `uid`/`gid`/`uname`/`gname` (default 1000/1000/`corpus`),
  `dos_datetime` (what a DOS date/time field holds), zip `method`, `encrypt`, `descriptor`,
  `comment`, `extras`, `host`, `dos_attrs`, tar `mtime_frac`, `xattrs`, `sparse_data`
  (offset and length of each data chunk), `unsafe` (why an extractor must refuse it), and
  `nested` (the manifest of an archive stored as this entry). Compressed streams give
  `decompressed_bytes`, `decompressed_sha256`, gzip `members` with their header fields,
  xz `checks`, zstd `frames`, and `payload` (the manifest of the tar inside). Content hashes
  are of the raw bytes, with no normalisation.
- `source/make_sources.py`: the archives as Python data; writes `source/spec.json`. To add a
  case, append it there and run
  `python3 source/make_sources.py && python3 build_corpus.py && python3 verify_corpus.py`.
- `build_corpus.py`: rebuilds `formats/` and `manifest.json` from `source/spec.json` (Python
  3.12 or later, standard library only). Times, owners, entry order and the ZipCrypto
  encryption header are fixed, and the deflate encoder is the script's own, so ZIP, tar, cpio,
  gzip, `.Z` and `.zst` files are byte-identical on every platform. bzip2, xz, LZMA, the two
  LZMA2 7z files and the bzip2/LZMA zip are as reproducible as libbzip2 and liblzma are; the
  repository's CI compares those by content.
- `verify_corpus.py`: reads every file and checks it against the manifest. `zipfile`,
  `tarfile`, `gzip`/`zlib`, `bz2` and `lzma` read the data (none of them wrote it); readers
  written in the script check what those modules hide (the zip central directory against each
  local header, data descriptors, 0x7075 CRCs; every tar header checksum, magic and the end
  marker; gzip header fields and member boundaries) and read what the standard library can't
  (cpio, 7z, `.Z`, Zstandard). On Python 3.14 `compression.zstd` reads the `.zst` files too.
  Prints `ALL OK`.

## How it was generated

1. Wrote the archives as data in `source/make_sources.py` and generated `source/spec.json`.
2. Wrote each format from its specification in `build_corpus.py`.
3. Wrote the verifier; checked that it flags 27 deliberately damaged copies (a changed data
   byte in each container, a wrong tar header checksum, a missing or extra end marker, a
   broken 0x7075 CRC, wrong sparse map, descriptor kind, encryption flag, pax uid, cpio CRC
   and hard-link target, 7z CRCs and mtime, xz check type, zstd checksum, `.Z` code, nested
   and payload entries).
4. Cross-checked with third-party tools (December 2026): Info-ZIP UnZip 6.0 (`unzip -t`,
   `zipinfo`) tests every zip except the LZMA entry it wasn't built with; GNU tar 1.35
   extracts every tar (except the unsafe one) to files that match the manifest, including both
   sparse files, and lists the .tar.gz/.bz2/.xz/.lzma copies (it needs the `compress` and `zstd`
   programs for the other two, which weren't installed); `gzip -t`, `bzip2 -t`,
   `xz -t`, `uncompress` and `gzip -d` (for `.Z`) accept every stream with the expected
   output. No 7-Zip or GNU cpio was at hand, so the 7z and cpio files have so far been read
   only by `verify_corpus.py`; checking them with `7z t` and `cpio -it` is a welcome
   contribution.
5. Built with Python 3.12 and 3.13 and compared hashes.

## Reader behaviour it shows

- **GNU tar vs Python's tarfile, sparse files:** GNU tar starts each sparse chunk's data on
  a new 512-byte block; tarfile reads the chunks back to back. They agree only when every
  chunk but the last is a multiple of 512 bytes, which is how GNU tar writes them and how
  t09/t10 are built. An earlier draft with 31-byte chunks read differently in each.
- **GNU tar 1.35** warns "implausibly old time stamp" for the 1969 entry in t11 and
  "Extracting contiguous files as regular files" for t08, and strips `../`, `sub/../../`
  and the leading `/` in t14.
- **tarfile `data` filter (3.12+)** on t14 rejects `../escaped.txt`, `sub/../../escaped-2.txt`
  and the absolute symlink, but accepts `/tmp/absolute.txt` (it strips the `/`) and the file
  under `escape-link/` (safe only because the link itself was refused).
- **UnZip 6.0** shows z04's names as `#U65e5...` escapes unless the locale is UTF-8, and
  without 0x7075 support it would show the `???.txt` fallbacks.
- **`gzip -l`** reports "extra field of 12 bytes ignored" for g01.

## Python standard library notes

- **`zipfile` on Windows** turns `\` in names into `/` when reading, so z14's `a/b` and
  `a\b` arrive as the same name. `verify_corpus.py` reads names from the central directory
  itself.
- **`tarfile`** removes the trailing `/` from directory names and applies pax global headers
  to the entries that follow; the comparison allows for the first and relies on the second.
