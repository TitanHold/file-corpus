# file-corpus
Example files and formats of every variety, if there are any types or examples missing please submit them.

## Contents

| Folder | What it holds |
| --- | --- |
| [`email/enron-mini/`](email/enron-mini/) | 1,041 real Enron messages in every mailbox format the Python standard library can write (EML, Maildir, MH, mbox, MMDF, Babyl, simulated Gmail Takeout, spec-built Apple `.emlx`, compressed and archived variants), with a manifest and the scripts that built and verify them |
| [`email/mime-edge/`](email/mime-edge/) | 26 hand-specified messages covering attachments, multipart (alternative, mixed, related, report, rfc822), HTML, RFC 2047/2231 encodings and non-ASCII charsets, in the same mailbox formats, with an intent-based manifest and build/verify scripts |
| [`documents/office-edge/`](documents/office-edge/) | 10 hand-specified documents as spec-built DOCX, ODT and PDF, 5 PDFs with structural twists (incremental update, xref/object streams, Flate, rotation, image-only page), and 6 workbooks as XLSX, ODS and CSV, with an intent-based manifest and build/verify scripts |
| [`archives/archive-edge/`](archives/archive-edge/) | 58 hand-specified archives and compressed streams written from their specifications: ZIP (Zip64, data descriptors, ZipCrypto, Unicode path extra, symlinks, bzip2/LZMA methods), tar (V7, ustar, GNU, pax, sparse, base-256, links, devices), cpio, 7z, gzip, bzip2, xz, LZMA, Unix compress and Zstandard, with nested and unsafe-path cases, an intent-based manifest and build/verify scripts |
