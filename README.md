# file-corpus
Example files and formats of every variety, if there are any types or examples missing please submit them.

## Contents

| Folder | What it holds |
| --- | --- |
| [`email/enron-mini/`](email/enron-mini/) | 1,041 real Enron messages in every mailbox format the Python standard library can write (EML, Maildir, MH, mbox, MMDF, Babyl, simulated Gmail Takeout, spec-built Apple `.emlx`, compressed and archived variants), with a manifest and the scripts that built and verify them |
| [`email/mime-edge/`](email/mime-edge/) | 26 hand-specified messages covering attachments, multipart (alternative, mixed, related, report, rfc822), HTML, RFC 2047/2231 encodings and non-ASCII charsets, in the same mailbox formats, with an intent-based manifest and build/verify scripts |
| [`documents/office-edge/`](documents/office-edge/) | 10 hand-specified documents as spec-built DOCX, ODT and PDF, 5 PDFs with structural twists (incremental update, xref/object streams, Flate, rotation, image-only page), and 6 workbooks as XLSX, ODS and CSV, with an intent-based manifest and build/verify scripts |
| [`medical-imaging/imaging-edge/`](medical-imaging/imaging-edge/) | 60 spec-built medical images from formula phantoms: DICOM (a CT series with DICOMDIR and 26 files across implicit/explicit/big-endian/deflated, RLE and lossless JPEG, multi-frame offset tables, colour, 1-bit, float, overlays, character sets, private and UN sequences), NIfTI-1/2, Analyze 7.5, MetaImage, NRRD and MGH/MGZ, plus 9 public MINC, ECAT, PAR/REC, JPEG 2000 DICOM and NIfTI samples with their source URL, licence, retrieval date and SHA-256 recorded in [`third-party/SOURCES.md`](medical-imaging/imaging-edge/third-party/SOURCES.md) |
