# file-corpus

> [!WARNING]
> **Status: Alpha — Active Development, Not Ready for Public Use.** `file-corpus` is in an early Alpha stage and under active development; APIs, interfaces, and formats may change without notice and it is not yet ready for production or public use. Beta builds are planned for Q1 2027.

Clean-room synthetic binary files, edge-case container fixtures, and reproducible test datasets across 10 file domains. Every category ships with deterministic build/verification scripts and an intent-based manifest. See the [**Project Wiki**](https://github.com/TitanHold/file-corpus/wiki) for full documentation.

## Contents

| Folder | What it holds |
| --- | --- |
| [`email/enron-mini/`](email/enron-mini/) | 1,041 real Enron messages in every mailbox format the Python standard library can write (EML, Maildir, MH, mbox, MMDF, Babyl, simulated Gmail Takeout, spec-built Apple `.emlx`, compressed and archived variants), with a manifest and the scripts that built and verify them |
| [`email/mime-edge/`](email/mime-edge/) | 26 hand-specified messages covering attachments, multipart (alternative, mixed, related, report, rfc822), HTML, RFC 2047/2231 encodings and non-ASCII charsets, in the same mailbox formats, with an intent-based manifest and build/verify scripts |
| [`documents/office-edge/`](documents/office-edge/) | 10 hand-specified documents as spec-built DOCX, ODT and PDF, 5 PDFs with structural twists (incremental update, xref/object streams, Flate, rotation, image-only page), and 6 workbooks as XLSX, ODS and CSV, with an intent-based manifest and build/verify scripts |
| [`archives/archive-edge/`](archives/archive-edge/) | 58 hand-specified archives and compressed streams written from their specifications: ZIP (Zip64, data descriptors, ZipCrypto, Unicode path extra, symlinks, bzip2/LZMA methods), tar (V7, ustar, GNU, pax, sparse, base-256, links, devices), cpio, 7z, gzip, bzip2, xz, LZMA, Unix compress and Zstandard, with nested and unsafe-path cases, an intent-based manifest and build/verify scripts |
| [`medical-imaging/imaging-edge/`](medical-imaging/imaging-edge/) | 60 spec-built medical images from formula phantoms: DICOM (a CT series with DICOMDIR and 26 files across implicit/explicit/big-endian/deflated, RLE and lossless JPEG, multi-frame offset tables, colour, 1-bit, float, overlays, character sets, private and UN sequences), NIfTI-1/2, Analyze 7.5, MetaImage, NRRD and MGH/MGZ, plus 9 public MINC, ECAT, PAR/REC, JPEG 2000 DICOM and NIfTI samples with their source URL, licence, retrieval date and SHA-256 recorded in [`third-party/SOURCES.md`](medical-imaging/imaging-edge/third-party/SOURCES.md) |
| [`ml-data/model-edge/`](ml-data/model-edge/) | 53 hand-specified model, dataset and index files written from their specifications: GGUF (metadata of every type, tokenizer and chat template, BF16, Q8_0/Q4_0/Q4_K blocks, LoRA adapter, big-endian, split), safetensors (every dtype incl. FP8, 0-d and empty tensors, sharded index, PEFT adapter), NumPy `.npy`/`.npz`, PyTorch zip checkpoints, Parquet (Snappy/gzip/Zstandard, dictionary, v2 pages, nested lists), SQLite (FTS5 RAG index, UTF-16, overflow pages), JSON Lines and a Hugging Face model folder, with negative fixtures, an intent-based manifest and build/verify scripts |
| [`disk-images/disk-edge/`](disk-images/disk-edge/) | 18 hand-specified disk images written from their specifications: ext2 and ext4 (indirect blocks, extents, unwritten extents, `metadata_csum`, shared xattr blocks, devices and links), squashfs with gzip and zstd (fragments, sparse blocks, export and xattr tables), FAT12/16/32 (long names, NT case flags, fragmentation, a deleted entry, FSInfo), the 12-partition ChromiumOS GPT with kernel attribute bits, 4Kn GPT, a corrupt primary GPT, MBR with logical partitions, fixed and dynamic VHD, VHDX, qcow2 v3 (zero and compressed clusters), a dm-verity hash tree, Zstandard-compressed images and a hybrid ISO 9660 installer image (Rock Ridge with continuation areas, Joliet, El Torito with BIOS and EFI entries, isohybrid MBR), with an intent-based manifest and build/verify scripts |
| [`executables/binary-edge/`](executables/binary-edge/) | 16 hand-specified executables, certificates and signatures written from their specifications, with TEST keys derived from public seeds: ELF (a static x86-64 executable that runs, a shared object that `dlopen()` loads, AArch64, a kernel module with an appended module signature), PE/COFF (PE32+ with imports, a PE32 DLL with exports, an ordinal-only export and a forwarder, an Authenticode-signed EFI application), X.509 DER and PEM, a PEM bundle, a `.p7b` chain, a detached CMS signature, PKCS#12, minisign and signify, with an intent-based manifest and build/verify scripts |
| [`images/ui-edge/`](images/ui-edge/) | 15 hand-specified UI images, icons, resource packs and fonts written from their specifications, with pixels from integer formulas: PNG (all row filters, 4-bit palette with tRNS, 16-bit grey, Adam7, split IDAT, text chunks), APNG, a multi-size ICO (32-bit and 8-bit BMP, PNG), SVG and SVGZ, WebP lossless (simple and extended containers), Chromium DataPack `.pak` v5 and v4, a TrueType font (cmap 4 and 12, composite glyph) and its WOFF, with an intent-based manifest and build/verify scripts |
| [`text/config-edge/`](text/config-edge/) | 59 hand-specified text files with their meaning recorded: documentation markup (Markdown, MDX, reStructuredText, AsciiDoc, man, DocBook, HTML in UTF-8 and windows-1252, RFC text, ABNF) with outlines; YAML (1.1 vs 1.2), TOML, JSON, JSONC, INI, `.env`, os-release, lsb-release, sysctl.d, Upstart, minijail seccomp, ALSA UCM2, xorg.conf, nftables and Cloudflare `_headers` with parsed values; a `git format-patch` with its before/after trees; a Gentoo ebuild, Manifest and distfile; checksum lists; PowerShell (BOM, no BOM, UTF-16) and Bash (LF, CRLF) scripts; serial-console and syslog logs; with negative fixtures and build/verify scripts |

## Cloning (SHA-256 Git)

This repository uses Git's **SHA-256 object format**. Cloning requires **Git `>= 2.41`** (and GitHub Actions workflows must use `actions/checkout@v7` or newer).

## Verification

Each domain ships a deterministic `verify_corpus.py` checker validating SHA-256 digests and structural invariants (and optional reference cross-checks where available):

```bash
python3 email/enron-mini/verify_corpus.py
python3 email/mime-edge/verify_corpus.py
python3 documents/office-edge/verify_corpus.py
python3 archives/archive-edge/verify_corpus.py
python3 medical-imaging/imaging-edge/verify_corpus.py
python3 ml-data/model-edge/verify_corpus.py
python3 disk-images/disk-edge/verify_corpus.py
python3 executables/binary-edge/verify_corpus.py
python3 images/ui-edge/verify_corpus.py
python3 text/config-edge/verify_corpus.py
```

## Contributing & Security

- New fixtures should be synthesized cleanly from specifications via `build_corpus.py` with zero personal data, live credentials, or unattributed third-party files; cryptographic test fixtures must use public-seed TEST keys only. See the [Contributing Fixtures Wiki](https://github.com/TitanHold/file-corpus/wiki/Contributing-Fixtures).
- Report security issues privately per [SECURITY.md](SECURITY.md).

## Language, Reproducibility & CI Quality Standards

- **Isolated Python Rebuilds (`python -I`):** Run all verification, source generation, corpus builds, and `.github/scripts/compare_rebuild.py` parity checks under `python -I` (isolated mode) across Python 3.12, 3.13, and 3.14 so committed fixtures match clean-room rebuilds byte-for-byte.
- **Python Static Analysis & Property Testing:** Adopt `ruff` (`ruff check` + `ruff format --check`), `mypy` type checking on generator/verifier scripts, and `hypothesis` property-based tests for parser/serializer invariants.
- **Shell & PowerShell Script Hygiene:** Lint tooling shell scripts with `ShellCheck` and PowerShell scripts with `PSScriptAnalyzer` (keeping intentional encoding/negative fixtures under `text/config-edge/` unaltered).
- **SHA-256 Provenance:** Record deterministic SHA-256 digests in every domain manifest and verify external public samples against pinned URLs and SHA-256 hashes in `third-party/sources.json` and `third-party/SOURCES.md`.
- **GitHub Actions Security (`zizmor`):** Audit `.github/workflows/*.yml` with `zizmor`, enforce `permissions: contents: read` and `persist-credentials: false`, pin actions to full 40-char SHAs (`actions/checkout@v7`+ for SHA-256 Git), and retain CodeQL.

## License

MIT License — see [LICENSE](LICENSE) (third-party public samples under `medical-imaging/imaging-edge/third-party/` carry explicit provenance and license metadata in [`SOURCES.md`](medical-imaging/imaging-edge/third-party/SOURCES.md)).
