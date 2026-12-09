# Office documents, spreadsheets and PDFs: edge cases with known content

10 documents and 6 workbooks, each written in every format it belongs to, plus 5 PDFs that
twist PDF's file structure: 57 files in all. Each document exists as **DOCX**, **ODT** and
**PDF**; each workbook as **XLSX**, **ODS** and one **CSV** per sheet. `manifest.json` records
what every file is meant to contain (metadata, headings, paragraphs with their bold/italic
runs, lists, tables with merged cells, footnotes, comments, tracked changes, links; sheets,
typed cell values, formulas and cached results, number formats, merged ranges, hidden
sheets; and for PDFs the text of every page). To test a reader or converter, read a file
and compare what you got with its manifest entry.

Everything under `formats/` was written by `build_corpus.py` from `source/spec.json`, from
the published specifications, without any office suite. Rebuilding gives the same files
(see [Files](#files) for the one caveat about zip compression).

## Source and licence

- **Content:** synthetic, written for this corpus in `source/make_sources.py`. All people
  and companies are fictional and the one URL uses the reserved `example.com` domain.
- **Licence:** MIT, as the rest of this repository.

## What the files exercise

### Documents (DOCX, ODT, PDF)

| # | Document | Covers |
| --- | --- | --- |
| d01 | `basic` | baseline: metadata, one heading, plain paragraphs |
| d02 | `unicode-scripts` | Latin with diacritics, Greek, Cyrillic, CJK, Arabic and Hebrew (stored in logical order), 4-byte emoji, a regional-indicator flag, a combining accent; in the PDF the text is set in a Type 3 font and is recoverable only through its ToUnicode CMap |
| d03 | `runs-and-whitespace` | bold/italic runs that split a word; leading, trailing and double spaces; tab and line break inside a paragraph; `& < > " '`; PDF string escapes `( ) \`; cp1252 punctuation (curly quotes, dashes, €, …) |
| d04 | `headings-and-lists` | heading levels 1-3, a bulleted list nested three deep, a numbered list, formatted runs inside list items |
| d05 | `tables` | header row, horizontal, vertical and 2x2 merges, empty cells, two paragraphs in one cell |
| d06 | `multi-page` | three pages from explicit page breaks, wrapping paragraphs, header and footer, A4 |
| d07 | `notes-comments-links` | two footnotes, a comment anchored on a word, an external hyperlink with `?` and `&`; PDF link annotation (`/URI`) and text annotation for the comment |
| d08 | `tracked-changes` | tracked insertion and deletion, including a deletion inside a word; the expected text is the *accepted* text |
| d09 | `empty-body` | metadata and no body text |
| d10 | `metadata-edges` | non-ASCII title, author and keywords, a keyword containing a comma, a line break in the description, a 1999 creation date; PDF Info strings in UTF-16BE |

### PDF structure variants (`pdf-structure/`)

Each is rebuilt from one document above, so the text to extract is that document's.

| # | File | Covers |
| --- | --- | --- |
| p01 | `incremental-update` | an update appended after `%%EOF` with its own xref section and `/Prev`; it replaces the Info dictionary (new title) and page 1's content. A reader that stops at the first xref gets the old title and heading |
| p02 | `xref-stream-objstm` | PDF 1.5 cross-reference stream instead of an xref table; every non-stream object packed into an object stream |
| p03 | `flate-split-content` | FlateDecode content streams, `/Contents` as an array, a text object split across the two streams, hex strings and `TJ` arrays with kerning |
| p04 | `rotated-mixed-pages` | `/Rotate 90` and `/Rotate 180`, an A3 page among A4 pages, Resources and MediaBox inherited from a nested Pages tree |
| p05 | `image-and-blank-pages` | an image-only page (no text layer, like a scan), a text page, and a page with no `/Contents` at all |

### Workbooks (XLSX, ODS, CSV)

| # | Workbook | Covers |
| --- | --- | --- |
| w01 | `basic-types` | integers, negatives, floats, `0.30000000000000004`, `1.5e+20`, `6.02e-23`, a 15-digit integer, booleans, an empty row |
| w02 | `dates-and-formats` | date, time and date-time cells; the Excel 1900 leap-year-bug boundary (1900-01-01, 1900-02-28, 1900-03-01 are serials 1, 59 and 61); percent, currency and two-decimal formats |
| w03 | `formulas-and-errors` | formulas with cached number, string and boolean results, references to a sheet whose name needs quoting, `#DIV/0!` and `#N/A` results, `SUM` over a range |
| w04 | `strings` | shared strings, an inline string, a rich-text cell, `00123`, a line break in a cell, padded and double spaces, XML specials, non-ASCII and emoji, a 2,000-character string, `1e5` and `=not a formula` as text |
| w05 | `sheets-and-layout` | four sheets named `Summary`, `Bob's data`, `Données 2026` and `Hidden calc` (hidden); a cell at `BZ200`; merged `A1:C1` and `A4:A6`; an empty sheet |
| w06 | `date1904` | the 1904 date system: same dates, serials 1,462 days smaller |

**Not covered yet:** password-protected or encrypted files, embedded images and charts in
DOCX/ODT/XLSX, fonts embedded in PDFs (TrueType/CFF), PDF forms, tagged PDF, right-to-left
paragraph direction, RTF, legacy `.doc`/`.xls` and archives (`.7z`, `.rar`). Additions are
welcome: append a case to `source/make_sources.py`.

## Formats

| Path in `formats/` | Format | How it was produced | Independent of any converter |
| --- | --- | --- | --- |
| `docx/` | Office Open XML WordprocessingML (ECMA-376) | XML written by `build_corpus.py`, zipped with `zipfile` | **spec-built** |
| `odt/` | OpenDocument Text 1.3 | XML written by `build_corpus.py`; `mimetype` first and stored | **spec-built** |
| `pdf/` | PDF 1.4 (ISO 32000-1), standard 14 fonts with WinAnsiEncoding, or a Type 3 font for d02 | objects and xref table written by `build_corpus.py` | **spec-built** |
| `pdf-structure/` | PDF 1.4 / 1.5 with the structural twists above | as `pdf/` | **spec-built** |
| `xlsx/` | Office Open XML SpreadsheetML | as `docx/` | **spec-built** |
| `ods/` | OpenDocument Spreadsheet 1.3 | as `odt/` | **spec-built** |
| `csv/<workbook>/sheetN.csv` | RFC 4180, UTF-8 with BOM, CRLF, one file per sheet in workbook order | Python `csv` module | yes |

DOCX, XLSX, ODT and ODS are open, published standards, so writing them from the spec is
legitimate; they are labelled spec-built because no office suite wrote them. Word, Excel
and LibreOffice write more than the minimum (settings, themes, font tables), so files saved
by those applications are still worth adding next to these.

What the PDF shows is the document laid out by a simple engine in `build_corpus.py`: one
text object per line, Helvetica, wrapping by character count. Because of that the PDF text
differs from the DOCX/ODT text in small, deliberate ways, all recorded in `pdf.pages`: a tab
is drawn as four spaces, list items carry their `•` or `1.` marker, a table row is one line
with cells joined by ` | `, a footnote mark is `[n]` and the notes follow the body, and the
header and footer appear on every page.

## Not included, and why

| Format | Why | What it needs |
| --- | --- | --- |
| `.doc`, `.xls`, `.ppt` (binary Office) | only Office or a converter writes them; [MS-DOC]/[MS-XLS] are documented but writing them from scratch is a project of its own | Word/Excel: *File › Save As › Word 97-2003* |
| `.pptx`, `.odp` | presentation formats; not started | a set of their own |
| `.pages`, `.numbers`, `.key` | proprietary Apple formats | Pages/Numbers/Keynote |
| PDFs from real producers | this set holds spec-built PDFs only | Word *Save as PDF*, LibreOffice *Export as PDF*, a browser's *Print to PDF* |

Producing any of these with a converter under test would make the corpus agree with that
converter by construction.

## Files

- `manifest.json`: counts, then per document `meta` (title, subject, author, keywords,
  description, language, created, modified), `header`, `footer`, `blocks` (each heading,
  paragraph and list item with its `text` and `runs` as `[text, bold, italic]` with
  neighbours of equal format merged; each table as `rows` of cell text, `null` where a
  merge covers the cell, and `merges` as `[row, col, rowspan, colspan]`; each page break),
  `footnotes`, `comments` (author, date, text, anchor text), `links`, `deleted` and
  `inserted` text, `files`, and `pdf` (the text lines of every page, page count, media
  boxes, rotation, Info title/author/subject/keywords, `/Lang`, link and text annotations).
  Per workbook: `date1904` and per sheet `name`, `hidden`, extent, `merges` and `cells`
  (each with `ref`, `type` in number/string/bool/error/date/time/datetime, `value`, `text`
  as CSV holds it, `format`, `formula` in A1 syntax and `formula_ods` in OpenFormula, the
  XLSX `serial` for dates, `rich` runs, `inline`). Text is compared exactly: no
  normalisation of white space, case or Unicode form.
- `source/make_sources.py`: the documents and workbooks as Python data; writes
  `source/spec.json`. To add a case, append it there and run
  `python3 source/make_sources.py && python3 build_corpus.py && python3 verify_corpus.py`.
- `build_corpus.py`: rebuilds `formats/` and `manifest.json` from `source/spec.json`
  (Python 3.12 or later, standard library only). PDFs, CSVs and the manifest are
  byte-identical on every rebuild. DOCX/XLSX/ODT/ODS are zips with fixed dates, attributes
  and entry order, but their deflate bytes depend on the zlib build (stock zlib, zlib-ng
  as in CPython 3.14 on Windows, Apple's); the repository's CI compares them by entry. PDF
  FlateDecode streams are produced by a small fixed-Huffman encoder in the script, so they
  don't depend on zlib.
- `verify_corpus.py`: reads every file with readers written in the script from the
  specifications (no code shared with `build_corpus.py`) and checks it against the
  manifest; also checks packaging (content types and relationship targets, the ODF
  `mimetype` entry, every PDF xref offset, CSV CRLF and BOM). Prints `ALL OK`.

## How it was generated

1. Wrote the documents and workbooks as data in `source/make_sources.py` and generated
   `source/spec.json`.
2. Wrote each format from its specification in `build_corpus.py`.
3. Wrote independent readers in `verify_corpus.py`; checked that they flag deliberately
   damaged copies (a lost bold run, a collapsed space, an unaccepted deletion, a changed
   link, a broken vMerge, a wrong ToUnicode entry, a missing `date1904`, a sheet no longer
   hidden, a bare LF in CSV).
4. Cross-checked the files with third-party readers (December 2026): LibreOffice 24.2
   (DOCX/ODT to text, XLSX/ODS to CSV), poppler `pdftotext` 24.02, pypdf 6.17 (strict
   mode), pdfminer.six 20260107, python-docx and openpyxl 3.1.5. All files open; the
   differences they show are listed below.
5. Built twice (Python 3.12 and 3.13) and compared hashes.

## Reader behaviour it shows

- **LibreOffice 24.2, XLSX dates before 1900-03-01:** serials 1 and 59 read as 1899-12-31
  and 1900-02-27, one day earlier than Excel shows them. LibreOffice doesn't reproduce
  Excel's fictional 1900-02-29. The ODS copies, which store ISO dates, read correctly.
- **openpyxl 3.1.5, 1904 workbook:** serial 0 (1904-01-01) comes back as `time(0, 0)`.
- **python-docx:** `Paragraph.text` leaves out runs inside `w:ins`, so d08 reads as
  "The term is  months."
- **LibreOffice text export of d08** includes the deleted text (`twelveeighteen`), since it
  exports with changes shown.
- **pdftotext** writes the Arabic and Hebrew lines of d02 in visual order, wrapped in
  directional marks; the manifest holds logical order.

## Python standard library notes

- **`zipfile.ZipInfo` on Windows** sets `create_system = 0`, elsewhere 3. The build sets it
  to 3 so that rebuilds match across platforms.
- **ODF white space:** `xml.etree` hands back literal text; collapsing runs of spaces and
  expanding `text:s` is the reader's job (ODF 1.3 part 3, 6.1.2). `verify_corpus.py`
  implements those rules.
