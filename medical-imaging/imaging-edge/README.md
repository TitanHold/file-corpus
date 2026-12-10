# Medical imaging: DICOM, NIfTI, Analyze, MetaImage, NRRD and MGH edge cases

60 synthetic files written from the format specifications, plus 9 public sample files
collected from other projects with their provenance recorded:

- **DICOM:** a 6-slice CT series with a DICOMDIR, and 26 single files covering every common
  transfer syntax except the lossy and JPEG 2000 ones (implicit/explicit VR, big endian,
  deflated, RLE, lossless JPEG), multi-frame with Basic and Extended Offset Tables, colour
  (RGB, YBR, palette), 1-bit segmentation, float pixel data, overlays, character sets,
  nested and private sequences, and malformed-but-common files (no preamble, no group length).
- **Volumes:** 23 cases in NIfTI-1, NIfTI-2, Analyze 7.5, MetaImage, NRRD and FreeSurfer
  MGH/MGZ: gzip and zlib compression, detached headers, both byte orders, scaling, 4-D,
  RGB, and orientation stored every way these formats allow.
- **Third-party** ([`third-party/SOURCES.md`](third-party/SOURCES.md)): MINC 1, MINC 2,
  ECAT 7, Philips PAR/REC, a JPEG 2000 DICOM, and NIfTI/MGZ files from NiBabel and pydicom,
  each with URL, licence, retrieval date and SHA-256.

`manifest.json` records what every file holds: which phantom, how stored values map to it,
the geometry, and SHA-256 hashes of the decoded voxels. To test a reader or converter, read a
file and compare what you got with its manifest entry. Everything under `formats/` was
written by `build_corpus.py`, and rebuilding gives byte-identical files.

## Source and licence

- **Synthetic files (`formats/`):** no patient data at all. Pixel values come from small
  integer formulas ("phantoms") in `build_corpus.py`; names are fictional (`Corpus^Phantom`,
  the PS3.5 `Yamada^Tarou` example) and URLs use `example.com`. Every DICOM file sets
  Patient Identity Removed to `YES`. MIT, as the rest of this repository.
- **Third-party files (`third-party/`):** NiBabel 5.5.0 test data (MIT; the PAR/REC phantom
  is PDDL 1.0) and one pydicom 3.0.2 test file that comes from GDCM (BSD-3-Clause). Only
  files with an explicit licence and no patient attributes were taken; the ones considered
  and rejected, and why, are listed in [`third-party/SOURCES.md`](third-party/SOURCES.md#considered-and-left-out).

## The phantoms

| Name | Shape | Type | What it is |
| --- | --- | --- | --- |
| `ct` | 32 x 24 x 6 | int16 (HU) | air -1000, a "bone" ring 1200+, graded "tissue", and a 3000+ marker at voxel (3, 4, k) that shows flips at a glance |
| `label` | 32 x 24 x 6 | uint8 | label map of `ct`: 0 air, 1 ring, 2 tissue, 3 marker |
| `mr` | 40 x 30 | uint16, 12 bits | MR-like slice, values 0-4095 |
| `rgb` | 20 x 15 | 3 x uint8 | red follows x, green follows y |
| `fmri` | 16 x 16 x 4 x 3 | float32 | time series; every value a multiple of 1/8, so float32 holds it exactly |
| `float2d` | 16 x 16 | float32 | one slice of `fmri` |
| `seg` | 7 x 5 x 3 | 1 bit | three binary frames of 35 bits each |

The `ct` volume is **oblique** (its column axis tilted by atan(3/4), so the direction cosines
are 0.8 and 0.6 and every expected affine is an exact decimal) and its voxels are **not
square** (0.5 x 0.75 x 2.5 mm), so a reader that swaps axes, ignores the tilt or mixes up
DICOM's row/column spacing order gets a visibly wrong answer.

## What the files exercise

### DICOM (`formats/dicom/`)

| # | File | Covers |
| --- | --- | --- |
| s01 | `ct-series/IM000001`-`IM000006`, `ct-series/DICOMDIR` | one CT file per slice, Explicit VR Little Endian; InstanceNumber runs against the slice position, so readers must sort by ImagePositionPatient; 12 bits stored in 16 with RescaleIntercept -1024; DICOMDIR with PATIENT/STUDY/SERIES/IMAGE records linked by byte offsets; extension-less names as media require |
| d01 | `d01-mr-implicit-vr.dcm` | Implicit VR Little Endian: no VRs, a reader needs a dictionary |
| d02 | `d02-mr-explicit-big-endian.dcm` | Explicit VR Big Endian (retired, still in archives): numbers and pixel words byte-swapped |
| d03 | `d03-mr-deflated.dcm` | Deflated Explicit VR Little Endian: everything after the file meta is raw deflate |
| d04 | `d04-ct-rle.dcm` | RLE Lossless, 16-bit as two PackBits segments (high bytes first), one fragment |
| d05 | `d05-ct-jpeg-lossless-sv1.dcm` | JPEG Lossless process 14, selection value 1 (the DICOM default), 12-bit |
| d06 | `d06-ct-jpeg-lossless-fragmented.dcm` | JPEG Lossless with predictor 7, 16-bit, one frame split across three fragments |
| d07 | `d07-rgb-interleaved.dcm` | RGB, PlanarConfiguration 0 |
| d08 | `d08-rgb-planar.dcm` | RGB, PlanarConfiguration 1 (all red, all green, all blue) |
| d09 | `d09-rgb-rle.dcm` | RLE colour: three segments regardless of PlanarConfiguration |
| d10 | `d10-ybr-full.dcm` | YBR_FULL uncompressed; a reader that ignores PhotometricInterpretation shows wrong colours |
| d11 | `d11-palette-color.dcm` | PALETTE COLOR: 8-bit indices into 256-entry 16-bit LUTs |
| d12 | `d12-signed-12bit-dirty-high-bits.dcm` | signed 12-bit in 16 with bits 12-15 set to `1010`: mask to BitsStored, sign-extend from HighBit |
| d13 | `d13-enhanced-ct-multiframe.dcm` | Enhanced CT, 6 frames; geometry only in Shared/Per-frame Functional Groups; frames stored top-down; undefined-length sequences and items |
| d14 | `d14-enhanced-ct-rle-offset-table.dcm` | multi-frame RLE with a filled Basic Offset Table |
| d15 | `d15-enhanced-ct-jpeg-extended-offset-table.dcm` | multi-frame lossless JPEG, empty Basic Offset Table, 64-bit Extended Offset Table and Lengths (VR OV) |
| d16 | `d16-segmentation-1bit.dcm` | Segmentation, BitsAllocated 1: 35-bit frames packed back to back, so frames 2 and 3 start mid-byte |
| d17 | `d17-float-pixel-data.dcm` | Float Pixel Data (7FE0,0008), VR OF; no (7FE0,0010) and no BitsStored |
| d18 | `d18-no-preamble-no-meta.dcm` | no preamble, no `DICM`, no file meta: a bare implicit VR data set; the transfer syntax must be guessed |
| d19 | `d19-meta-without-group-length.dcm` | file meta without (0002,0000): find the end of group 0002 by tag |
| d20 | `d20-charset-utf8.dcm` | ISO_IR 192: Latin, Greek, Cyrillic, CJK, a 4-byte emoji; all three PN component groups |
| d21 | `d21-charset-iso2022-jp.dcm` | `ISO 2022 IR 6\ISO 2022 IR 87`: JIS X 0208 entered with `ESC $ B`, left with `ESC ( B` before every delimiter (the PS3.5 H.3.1 example) |
| d22 | `d22-charset-latin1.dcm` | ISO_IR 100: bytes above 0x7F that are not UTF-8 |
| d23 | `d23-sequences-private-vrs.dcm` | undefined-length and nested sequences, an empty item and an empty sequence; a private block with FD, SV, UV, AT, SS, UT, UC, UR, FL, odd-length OB; a private sequence; an undefined-length **UN** element holding implicit VR items (must be parsed as a sequence, PS3.5 6.2.2); a standard attribute written as UN; DT with fraction and offset |
| d24 | `d24-odd-length-rgb.dcm` | 3x3 RGB: 27 pixel bytes padded to 28 |
| d25 | `d25-overlay.dcm` | overlay plane in group 6000, 1 bit per pixel |
| d26 | `d26-mr-jpeg-lossless-ssss16.dcm` | lossless JPEG at 16-bit precision whose first difference is -32768: category SSSS 16, which has no additional bits (T.81 H.1.2.2) |

### Volumes

| # | Files | Phantom | Covers |
| --- | --- | --- | --- |
| v01 | `nifti/v01-ct-qform.nii` | ct | NIfTI-1, orientation only in the quaternion (qform_code 1, sform_code 0) |
| v02 | `nifti/v02-ct-qform.nii.gz` | ct | v01 gzipped |
| v03 | `nifti/v03-ct-pair.hdr` + `.img` | ct | two-file NIfTI-1 (magic `ni1`, vox_offset 0) |
| v04 | `nifti/v04-ct-big-endian.nii` | ct | big-endian NIfTI-1 |
| v05 | `nifti/v05-ct-scaled-extension.nii` | ct | scl_slope 0.5 / scl_inter -1024; sform only; a header extension (ecode 6) moves vox_offset to 432 |
| v06 | `nifti/v06-fmri-4d.nii` | fmri | 4-D float32, TR in pixdim[4], xyzt_units, dim_info and slice timing fields |
| v07 | `nifti/v07-rgb24.nii` | rgb | datatype 128 (RGB24) |
| v08 | `nifti/v08-label-qform-sform-differ.nii` | label | intent LABEL; qform and sform disagree by 10 mm (nibabel, ITK and FSL use the sform) |
| v09 | `nifti/v09-ct-nifti2.nii` | ct | NIfTI-2: 540-byte header, 64-bit fields |
| v10 | `analyze/v10-ct.hdr` + `.img` | ct | Analyze 7.5: no orientation, only voxel sizes and SPM's origin voxel |
| v11 | `metaimage/v11-ct.mha` | ct | single-file MetaImage, oblique TransformMatrix |
| v12 | `metaimage/v12-ct.mhd` + `.raw` | ct | detached MetaImage |
| v13 | `metaimage/v13-fmri-4d.mha` | fmri | 4-D, `CompressedData = True` (zlib) |
| v14 | `metaimage/v14-rgb.mha` | rgb | `ElementNumberOfChannels = 3` |
| v15 | `metaimage/v15-ct-big-endian.mha` | ct | `BinaryDataByteOrderMSB = True` |
| v16 | `nrrd/v16-ct.nrrd` | ct | attached raw NRRD, LPS space, oblique space directions |
| v17 | `nrrd/v17-ct-gzip.nrrd` | ct | `encoding: gzip` |
| v18 | `nrrd/v18-ct.nhdr` + `.raw` | ct | detached header with `data file:` |
| v19 | `nrrd/v19-label-ascii.nrrd` | label | `encoding: ascii` |
| v20 | `nrrd/v20-fmri-4d-big-endian.nrrd` | fmri | 4-D, big endian, a `list` axis with space direction `none` |
| v21 | `nrrd/v21-rgb.nrrd` | rgb | colour as a fastest `RGB-color` axis, no space, NaN spacing on the colour axis |
| v22 | `mgh/v22-ct.mgh` | ct | FreeSurfer MGH: big endian, Mdc + c_ras (RAS at the volume centre), optional tail |
| v23 | `mgh/v23-ct.mgz` | ct | the same, gzipped |

### Third-party files (`third-party/`)

| File | Format | Why it is here |
| --- | --- | --- |
| `nibabel/standard.nii.gz` | NIfTI-1 | NiBabel's synthetic reference mask |
| `nibabel/example_nifti2.nii.gz` | NIfTI-2 | NIfTI-2 written by another implementation |
| `nibabel/test.mgz` | MGZ | written by FreeSurfer's own `mri_volsynth` |
| `nibabel/tiny.mnc` | MINC 1 (netCDF) | a format this set doesn't write |
| `nibabel/minc2_1_scale.mnc` | MINC 2 (HDF5) | a format this set doesn't write |
| `nibabel/tinypet.v` | ECAT 7 | PET format this set doesn't write |
| `nibabel/phantom_EPI_asc_CLEAR_2_1.PAR` + `.REC` | Philips PAR/REC | real scanner output, of a phantom |
| `pydicom-gdcm/GDCMJ2K_TextGBR.dcm` | DICOM, JPEG 2000 Lossless | the only JPEG 2000 here; non-conformant JP2 wrapper inside the fragment, YBR_RCT |

**Not covered yet:** lossy JPEG (baseline/extended), JPEG-LS, JPEG 2000 written by this set,
HTJ2K, video transfer syntaxes, DICOM SR/RT/waveform objects, Siemens CSA and other vendor
private headers, Interfile, GIfTI/CIfTI, NIfTI `.nii` with a `.nia` ASCII header. Additions
are welcome: add a case to `build_corpus.py`, or a permissively licensed file to
`third-party/` with its record in `sources.json` and `SOURCES.md`.

## Formats

| Path | Format | How it was produced | Independent of any converter |
| --- | --- | --- | --- |
| `formats/dicom/` | DICOM PS3.10 files, PS3.5 encodings | `build_corpus.py`; RLE, deflate and lossless JPEG encoders in the script | **spec-built** |
| `formats/nifti/` | NIfTI-1, NIfTI-2 | `build_corpus.py` from nifti1.h / nifti2.h | **spec-built** |
| `formats/analyze/` | Analyze 7.5 | `build_corpus.py` from the Mayo dbh.h layout | **spec-built** |
| `formats/metaimage/` | MetaImage (ITK MetaIO) | `build_corpus.py` | **spec-built** |
| `formats/nrrd/` | NRRD 4 (teem) | `build_corpus.py` | **spec-built** |
| `formats/mgh/` | FreeSurfer MGH/MGZ | `build_corpus.py` from FreeSurfer's file-format notes | **spec-built** |
| `third-party/` | as listed above | downloaded unchanged | written by other projects |

The DICOM files are built to exercise readers. Their pixel, geometry and encoding modules are
complete and correct, but they have not been validated against every Type 1 attribute of
their IODs with a tool such as dciodvfy, so don't use them to test an IOD validator.

## Not included, and why

| Format | Why | What it needs |
| --- | --- | --- |
| Lossy JPEG, JPEG-LS, JPEG 2000 written here | a DCT or wavelet encoder in the standard library is a project of its own, and lossy results have no exact expected values | files from dcmtk (`dcmcjpeg`, `dcmcjpls`), GDCM (`gdcmconv --j2k`) or OpenJPEG, recorded as third-party |
| MINC, ECAT, PAR/REC written here | MINC 2 is HDF5; ECAT and PAR/REC are vendor formats | covered by the third-party files |
| Real patient scans | privacy | de-identified public collections, e.g. TCIA (CC BY), added to `third-party/` |

Producing any of these with a converter under test would make the corpus agree with that
converter by construction.

## Files

- `manifest.json`: counts; `phantoms` (name, shape, dtype, SHA-256 of the canonical voxels);
  `dicom_series` (per file: instance number, slice index, SOP instance UID, position, pixel
  hash; the DICOMDIR's record order; the HU volume hash after sorting by position and the
  LPS affine); `dicom` (per file: transfer syntax, SOP class, preamble/meta presence,
  expected attribute values as a reader should report them, raw PatientName bytes for the
  charset cases, and `pixel`: shape, photometric, bits, encapsulation details such as
  fragment count and offset tables, and `stored` with the canonical kind, count, SHA-256 and
  sample pixels); `volumes` (per case: files with sizes and hashes, phantom, dims, stored
  dtype and hash, scaling, `value_sha256` after scaling, and geometry: `affine_ras`,
  `affine_lps`, spacing, which NIfTI transform is authoritative); and `third_party` (a copy of
  `third-party/sources.json`).
  **Canonical voxel bytes:** values little-endian, x fastest then y, z, t (for DICOM: column,
  row, frame in file order); RGB/YBR three bytes per pixel interleaved whatever the planar
  configuration; 1-bit pixels one byte (0/1) each; signed DICOM values after masking to
  BitsStored and sign extension.
- `build_corpus.py`: writes `formats/` and `manifest.json` (Python 3.12 or later, standard
  library only). Byte-identical on every rebuild and platform: the deflate, gzip and zlib
  streams come from an encoder in the script (the same as `archives/archive-edge`), UIDs are
  UUID-derived (`2.25.…`) from fixed names, and all dates are fixed.
- `verify_corpus.py`: reads every file with readers written in the script (no code shared
  with the builder), checks it against the manifest and prints `ALL OK`. It also walks the
  DICOMDIR by offsets, follows offset tables to split frames, applies palette LUTs and
  rescale, rebuilds each format's affine from its own header fields, and checks each
  third-party file's hash and structure (header dimensions, netCDF dimensions, HDF5 and ECAT
  magic, PAR image lines, the JPEG 2000 SIZ marker).
- `third-party/SOURCES.md`, `third-party/sources.json`: provenance of every collected file
  (URL pinned to a release tag, licence, retrieval date, SHA-256, original source, what
  upstream's tests expect). Cite files from here.
- `third-party/fetch_third_party.py`: re-downloads every URL and checks the bytes still
  match; `--write` restores the local copies.

## How it was generated

1. Defined the phantoms and geometry in `build_corpus.py` and wrote each format from its
   specification: DICOM PS3.5 (encodings, RLE Annex G, encapsulation Annex A.4, character
   sets Annex H) and PS3.10 (file meta, DICOMDIR), ITU T.81 Annex H (lossless JPEG), nifti1.h
   and nifti2.h, the Analyze 7.5 header layout, MetaIO, the teem NRRD format page and the
   FreeSurfer MGH description.
2. Wrote independent readers in `verify_corpus.py` and checked that they catch deliberately
   damaged copies: a flipped JPEG or RLE bit, a Basic or Extended Offset Table entry moved,
   a changed InStackPositionNumber, ImageOrientationPatient or swapped PixelSpacing in one
   series file, a broken DICOMDIR offset or file ID, a cleared PixelRepresentation, a changed
   LUT entry, overlay or segmentation bit, a NIfTI quaternion, scl_slope or sform_code, a
   transposed MetaImage TransformMatrix, a wrong NRRD endian, an MGH c_ras, an Analyze
   origin, a corrupted zlib stream and a changed third-party byte.
3. Cross-checked with third-party decoders (December 2026): FFmpeg 6.1.1 decodes the lossless
   JPEG codestreams to the expected values for all seven predictors at 12 and 16 bits, except
   where a difference falls in category 16 (d26, see below);
   ImageMagick 6.9.12 decodes implicit, explicit and big-endian 16-bit, 16-bit RLE and both
   RGB planar configurations to the expected values (see below for what it can't read).
4. Collected the third-party files from tag-pinned URLs, compared them with the copies in the
   NiBabel 5.5.0 and pydicom 3.0.2 wheels on PyPI, and recorded their provenance.
5. Built twice (Python 3.12 and 3.13) and compared hashes: identical.

## Reader behaviour it shows

- **ImageMagick 6.9.12 (`dcm:` coder):** rejects every file with BitsStored 12 in 16
  ("insufficient image data"), reads 16-bit pixels correctly once BitsStored is 16; can't
  read Deflated Explicit VR or RLE colour (pydicom's own `SC_rgb_rle.dcm` fails the same
  way); detects some DICOM files as TIFF when the preamble holds a TIFF header, unless the
  `dcm:` prefix is given; writes 16-bit raw output in the input file's byte order.
- **FFmpeg 6.1.1:** decodes lossless JPEG with precision below 16 to 16-bit output shifted
  left by 16 - precision bits.

## Python standard library quirks found while building

- The `iso2022_jp` codec returns to ASCII (`ESC ( B`) only at the end of each `encode()`
  call, so each PN component is encoded separately and joined with ASCII `^` and `=`, which
  is what PS3.5 requires. A JIS X 0208 character can contain byte 0x5C, so readers must
  decode before splitting on `\`.
- `zlib.compress` output depends on the zlib build (zlib, zlib-ng, Apple's), so the gzip,
  zlib and deflated-DICOM streams use the script's own encoder and only `zlib.crc32` (whose
  value is fixed) comes from zlib.

## Bugs it has found

- **FFmpeg 6.1.1, lossless JPEG (`mjpeg` decoder):** after a difference of category SSSS 16,
  FFmpeg reads 16 additional bits, where T.81 H.1.2.2 says there are none (the difference is
  always 32768), so the rest of the scan decodes to garbage. Shows on `d26-mr-jpeg-lossless-ssss16.dcm`
  (all 1,200 pixels wrong); the same image shifted up by 1, which never needs category 16,
  decodes correctly. Not yet reported upstream.

Record new ones here: tool, symptom, file, fix link.
