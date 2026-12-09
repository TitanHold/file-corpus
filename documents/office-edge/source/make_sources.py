#!/usr/bin/env python3
"""
make_sources.py — Write the hand-specified documents and workbooks of the office-edge corpus
to source/spec.json.

spec.json is the single source every format is written from, and it is also the ground
truth: what each document or workbook is *meant* to contain (metadata, headings, paragraphs
with their bold/italic runs, lists, tables with merged cells, footnotes, comments, tracked
changes; sheets, typed cell values, formulas and their cached results, merged ranges). A
reader is checked against these intentions, not against what some other reader made of
the files.

Usage:  python3 source/make_sources.py   (rewrites source/spec.json)

All people, companies and addresses are fictional; links use the reserved example.* domains.
"""

from __future__ import annotations

import json
import os
from typing import Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))


# ---------------------------------------------------------------- run / block helpers
# A paragraph is a list of runs. A run is {"t": text} plus optional flags:
#   "b"/"i": bold/italic; "link": URL; "ins"/"del": tracked insertion/deletion (author);
#   "footnote": note text (a reference mark with no text of its own);
#   "comment": {"author", "date", "text"} anchored on the run's text.
# "\t" in text is a tab and "\n" a line break inside the paragraph.

def R(t: str, b: bool = False, i: bool = False, **kw) -> Dict:
    run: Dict = {"t": t}
    if b:
        run["b"] = True
    if i:
        run["i"] = True
    run.update(kw)
    return run


def P(*runs) -> Dict:
    return {"kind": "paragraph", "runs": [R(r) if isinstance(r, str) else r for r in runs]}


def H(level: int, text: str) -> Dict:
    return {"kind": "heading", "level": level, "runs": [R(text)]}


def LI(kind: str, level: int, *runs) -> Dict:
    return {"kind": "list_item", "list": kind, "level": level,
            "runs": [R(r) if isinstance(r, str) else r for r in runs]}


def TABLE(rows: List[List[Optional[str]]], merges: Optional[List[List[int]]] = None) -> Dict:
    """rows: cell text, or None where a merged cell covers the position. Cell text may hold
    "\n\n" to separate paragraphs inside the cell. merges: [row, col, rowspan, colspan]."""
    return {"kind": "table", "rows": rows, "merges": merges or []}


PAGE_BREAK = {"kind": "page_break"}

LOREM = ("Ledger reconciliation for the northern depots ran late again this quarter, "
         "mostly because three warehouses still post their receipts on paper and the "
         "scans arrive in batches. ")


def doc(id_: str, covers: List[str], title: str, author: str, blocks: List[Dict], *,
        subject: str = "", keywords: Optional[List[str]] = None, description: str = "",
        language: str = "en-US", created: str = "2026-03-02T09:15:00Z",
        modified: str = "2026-03-04T16:40:00Z", page: str = "letter",
        header: Optional[str] = None, footer: Optional[str] = None,
        unicode_font: bool = False) -> Dict:
    return {
        "id": id_, "covers": covers,
        "meta": {"title": title, "subject": subject, "author": author,
                 "keywords": keywords or [], "description": description,
                 "language": language, "created": created, "modified": modified},
        "page": page, "header": header, "footer": footer,
        # PDF only: the standard 14 fonts cover WinAnsi (cp1252) text; anything else is set
        # in a Type 3 font whose text is only recoverable through its ToUnicode CMap.
        "unicode_font": unicode_font,
        "blocks": blocks,
    }


# ---------------------------------------------------------------- documents

DOCUMENTS = [
    doc("d01-basic", ["baseline: metadata, one heading, plain paragraphs"],
        "Quarterly Depot Report", "Avery Example",
        [H(1, "Quarterly Depot Report"),
         P("This report covers the depots in Riverton, Oakfield and Bramble Cross."),
         P("Totals are in the attached workbook; figures here are rounded to the nearest unit."),
         P("Prepared for the operations review on 9 March 2026.")],
        subject="Operations", keywords=["depots", "quarterly", "report"],
        description="Baseline document with plain paragraphs."),

    doc("d02-unicode-scripts",
        ["Latin with diacritics", "Greek", "Cyrillic", "CJK", "Arabic and Hebrew (RTL, logical order)",
         "4-byte UTF-8 emoji and a regional-indicator flag", "combining character (NFD) kept as is",
         "PDF: Type 3 font, text recoverable only via ToUnicode"],
        "Grüße – Привет – こんにちは", "Jörg Müller",
        [H(1, "Grüße aus Köln ✓"),
         P("Ελληνικά: Καλημέρα κόσμε."),
         P("Русский: Съешь же ещё этих мягких французских булок."),
         P("日本語：東京の天気は晴れです。中文：你好，世界。"),
         P("العربية: مرحبا بالعالم"),
         P("עברית: שלום עולם"),
         P("Emoji: 😀 🚀 🇩🇪 and é (e + combining acute)."),
         ],
        language="de-DE", keywords=["unicode", "Ünïcödé"], unicode_font=True,
        description="Multi-script text; RTL is stored in logical order."),

    doc("d03-runs-and-whitespace",
        ["bold/italic runs that split a word", "leading, trailing and double spaces",
         "tab and line break inside a paragraph", "XML special characters & < > \" '",
         "PDF literal-string escapes ( ) \\", "cp1252 punctuation (smart quotes, dashes, €)"],
        "Runs & whitespace", "Avery Example",
        [P(R("Un"), R("believ", b=True), R("able", i=True), R(" results: "),
           R("bold", b=True), R(" and "), R("both", b=True, i=True), R(".")),
         P("  two leading spaces, double  space, and trailing  "),
         P("Name:\tAvery\tRole:\tEditor"),
         P("First line\nsecond line after a line break"),
         P("Escapes: 5 < 6 & 7 > 3, \"quoted\" and 'single', a\\b, (parens) and )odd(."),
         P("Punctuation: “curly” ‘quotes’ – en dash — em dash … ellipsis € 12,50 • bullet")],
        description="Runs, whitespace and characters that writers must escape."),

    doc("d04-headings-and-lists",
        ["heading levels 1-3", "bulleted list nested to level 2", "numbered list",
         "list items with formatted runs"],
        "Depot Checklist", "Bea Ortiz",
        [H(1, "Depot Checklist"),
         H(2, "Before opening"),
         LI("bullet", 0, "Check the loading bay doors"),
         LI("bullet", 1, "North bay"),
         LI("bullet", 1, "South bay"),
         LI("bullet", 2, "Roller shutter ", R("sensor", b=True)),
         LI("bullet", 0, "Switch on the scanners"),
         H(2, "Closing steps"),
         LI("number", 0, "Count the cash float"),
         LI("number", 0, "Lock the ", R("cage", i=True)),
         LI("number", 0, "Set the alarm"),
         H(3, "If the alarm fails"),
         P("Call the duty manager before leaving the site.")],
        keywords=["checklist"]),

    doc("d05-tables",
        ["table with header row", "horizontal merge (colspan)", "vertical merge (rowspan)",
         "2x2 merge", "empty cell", "two paragraphs in one cell", "paragraphs around a table"],
        "Stock by depot", "Avery Example",
        [P("Stock counts at the end of February:"),
         TABLE([["Depot", "Item", "Count", "Note"],
                ["Riverton", "Pallets", "120", ""],
                [None, "Crates", "45", "Recounted\n\nafter audit"],
                ["Oakfield", "Pallets", "88", "Shared with Bramble"],
                ["Totals (both depots, all items)", None, "253", None],
                ["Closed", None, "", ""],
                [None, None, "", ""]],
               merges=[[1, 0, 2, 1], [4, 0, 1, 2], [3, 3, 2, 1], [5, 0, 2, 2]]),
         P("Counts are provisional.")]),

    doc("d06-multi-page",
        ["three pages from explicit page breaks", "long paragraphs that wrap",
         "header and footer text", "A4 page size"],
        "Depot handbook (excerpt)", "Cam Rivers",
        [H(1, "Part one"), P(LOREM * 4), P(LOREM * 2),
         PAGE_BREAK,
         H(1, "Part two"), P(LOREM * 3),
         PAGE_BREAK,
         H(1, "Part three"), P("End of the excerpt.")],
        page="a4", header="Depot handbook", footer="Internal use only",
        language="en-GB"),

    doc("d07-notes-comments-links",
        ["two footnotes (body text excludes the note text)", "comment anchored on a word",
         "external hyperlink", "PDF: link annotation with /URI"],
        "Supplier notes", "Avery Example",
        [P("Deliveries from Northwind", R("", footnote="Northwind Freight, contract NF-2291."),
           " are now weekly."),
         P("The ", R("revised", comment={"author": "Bea Ortiz", "date": "2026-03-03T10:00:00Z",
                                         "text": "Revised by whom?"}),
           " schedule starts in April", R("", footnote="Subject to the April review."), "."),
         P("Details are on the ", R("supplier portal", link="https://portal.example.com/suppliers?id=42&view=full"),
           " page.")]),

    doc("d08-tracked-changes",
        ["tracked insertion", "tracked deletion (deleted text is not part of the accepted text)",
         "change inside a word"],
        "Contract draft", "Dee Walsh",
        [P("The term is ", R("twelve", **{"del": "Dee Walsh"}), R("eighteen", ins="Dee Walsh"),
           " months."),
         P("Payment is due within 30 days", R(" of invoice", ins="Bea Ortiz"), "."),
         P("Colo", R("u", **{"del": "Bea Ortiz"}), "r and finish to match the sample.")]),

    doc("d09-empty-body", ["metadata only, no body text"], "Empty", "Avery Example", []),

    doc("d10-metadata-edges",
        ["non-ASCII title, author and keywords", "keywords with a comma inside one keyword",
         "description with a line break", "PDF Info strings in UTF-16BE with BOM",
         "timestamps in UTC"],
        "Résumé — Zoë Ångström", "Zoë Ångström",
        [P("Metadata is the point of this file.")],
        subject="Ünïcode metadata", keywords=["résumé", "Smith, J.", "日本"],
        description="Line one\nline two", language="sv-SE",
        created="1999-12-31T23:59:59Z", modified="2026-02-28T12:00:00Z"),
]


# ---------------------------------------------------------------- workbooks
# A cell is a dict with exactly one value key:
#   "n": number (int or float) | "s": string | "b": bool | "e": error code
#   "date": "YYYY-MM-DD" | "time": "HH:MM:SS" | "datetime": "YYYY-MM-DDTHH:MM:SS"
# and optional keys:
#   "f": formula in A1 syntax without "=" (the value above is its cached result)
#   "fmt": "percent" | "currency" | "decimal2" (number formats)
#   "rich": [[text, bold, italic], ...] (string as formatted runs) | "inline": true (XLSX inline string)

def N(v, **kw):
    return {"n": v, **kw}


def S(v, **kw):
    return {"s": v, **kw}


def sheet(name: str, cells: Dict[str, Dict], *, hidden: bool = False,
          merges: Optional[List[str]] = None) -> Dict:
    return {"name": name, "hidden": hidden, "cells": cells, "merges": merges or []}


def wb(id_: str, covers: List[str], title: str, sheets: List[Dict], *,
       date1904: bool = False, author: str = "Avery Example") -> Dict:
    return {"id": id_, "covers": covers, "date1904": date1904,
            "meta": {"title": title, "author": author, "created": "2026-03-02T09:15:00Z",
                     "modified": "2026-03-04T16:40:00Z"},
            "sheets": sheets}


WORKBOOKS = [
    wb("w01-basic-types",
       ["integers, negatives, floats, 0.1+0.2 precision, scientific magnitudes",
        "booleans", "empty cells between values", "header row of strings"],
       "Basic types",
       [sheet("Data", {
           "A1": S("Label"), "B1": S("Value"),
           "A2": S("integer"), "B2": N(42),
           "A3": S("negative"), "B3": N(-7),
           "A4": S("float"), "B4": N(3.14159),
           "A5": S("0.1+0.2"), "B5": N(0.30000000000000004),
           "A6": S("large"), "B6": N(1.5e+20),
           "A7": S("tiny"), "B7": N(6.02e-23),
           "A8": S("true"), "B8": {"b": True},
           "A9": S("false"), "B9": {"b": False},
           "A11": S("after an empty row"), "B11": N(0),
           "D2": N(123456789012345),  # 15 significant digits, Excel's display limit
       })]),

    wb("w02-dates-and-formats",
       ["dates, times and date-times stored as serial numbers (XLSX) or ISO values (ODS)",
        "Excel 1900 leap-year bug boundary: 1900-01-01, 1900-02-28, 1900-03-01",
        "percent, currency and 2-decimal number formats"],
       "Dates and number formats",
       [sheet("Dates", {
           "A1": S("What"), "B1": S("Value"),
           "A2": S("date"), "B2": {"date": "2026-03-09"},
           "A3": S("time"), "B3": {"time": "13:45:30"},
           "A4": S("datetime"), "B4": {"datetime": "2026-03-09T08:30:00"},
           "A5": S("first serial day"), "B5": {"date": "1900-01-01"},
           "A6": S("day before fake leap day"), "B6": {"date": "1900-02-28"},
           "A7": S("day after fake leap day"), "B7": {"date": "1900-03-01"},
           "A8": S("percent"), "B8": N(0.125, fmt="percent"),
           "A9": S("currency"), "B9": N(1234.5, fmt="currency"),
           "A10": S("two decimals"), "B10": N(2.0, fmt="decimal2"),
       })]),

    wb("w03-formulas-and-errors",
       ["formulas with cached numeric, string and boolean results",
        "cross-sheet reference to a sheet name with a space",
        "error results #DIV/0! and #N/A", "SUM over a range"],
       "Formulas",
       [sheet("Input data", {
           "A1": N(10), "A2": N(32), "A3": N(0),
           "B1": S("north"),
        }),
        sheet("Calc sheet", {
           "A1": N(42, f="SUM('Input data'!A1:A2)"),
           "A2": N(84, f="A1*2"),
           "A3": S("NORTH", f="UPPER('Input data'!B1)"),
           "A4": {"b": True, "f": "A2>A1"},
           "A5": {"e": "#DIV/0!", "f": "'Input data'!A1/'Input data'!A3"},
           "A6": {"e": "#N/A", "f": "NA()"},
        })]),

    wb("w04-strings",
       ["shared strings and an inline string (XLSX)", "rich-text runs in one cell",
        "leading zeros kept as text", "line break inside a cell", "leading/trailing/double spaces",
        "XML special characters", "non-ASCII and emoji", "a 2,000-character string",
        "a string that looks like a number and one that looks like a formula"],
       "Strings",
       [sheet("Text", {
           "A1": S("00123"),
           "A2": S("line one\nline two"),
           "A3": S("  padded  and  double  "),
           "A4": S("<tag> & \"quotes\" 'apos'"),
           "A5": S("Grüße, Привет, 你好, مرحبا, 😀"),
           "A6": S("Bold then italic", rich=[["Bold", True, False], [" then ", False, False],
                                             ["italic", False, True]]),
           "A7": S("inline string", inline=True),
           "A8": S("x" * 1990 + "0123456789"),
           "A9": S("1e5"),
           "A10": S("=not a formula"),
           "B1": S("00123"),  # repeated value: shared string reused
       })]),

    wb("w05-sheets-and-layout",
       ["four sheets; names with a space, an apostrophe and non-ASCII", "hidden sheet",
        "sparse cells far from A1 (column BZ, row 200)", "merged ranges", "empty sheet"],
       "Sheets and layout",
       [sheet("Summary", {"A1": S("Merged title"), "A3": N(1), "B3": N(2), "C3": N(3),
                          "A4": S("tall merge")},
              merges=["A1:C1", "A4:A6"]),
        sheet("Bob's data", {"A1": S("first"), "BZ200": S("far corner"), "C50": N(50)}),
        sheet("Données 2026", {}),
        sheet("Hidden calc", {"A1": S("secret"), "A2": N(7)}, hidden=True)]),

    wb("w06-date1904",
       ["1904 date system (classic Mac Excel): same dates, different serial numbers",
        "a date before 1904 can't be stored as a 1904 serial, so none is used"],
       "1904 dates",
       [sheet("Dates", {"A1": S("date"), "B1": {"date": "2026-03-09"},
                        "A2": S("epoch"), "B2": {"date": "1904-01-01"},
                        "A3": S("datetime"), "B3": {"datetime": "1999-12-31T23:59:59"}})],
       date1904=True),
]


# ---------------------------------------------------------------- PDF structure variants
# Extra PDFs, each rebuilt from one document above with a structural twist that readers
# often get wrong. The text a reader should extract is the base document's.

PDF_VARIANTS = [
    {"id": "p01-incremental-update", "base": "d01-basic",
     "covers": ["incremental update appended after %%EOF", "second xref section with /Prev",
                "updated /Info: the newer Title wins", "a page's content replaced in the update"],
     "updated_title": "Quarterly Depot Report (rev. 2)"},
    {"id": "p02-xref-stream-objstm", "base": "d04-headings-and-lists",
     "covers": ["PDF 1.5 cross-reference stream instead of an xref table",
                "objects packed in an object stream (/Type /ObjStm)"]},
    {"id": "p03-flate-split-content", "base": "d03-runs-and-whitespace",
     "covers": ["FlateDecode content streams", "page /Contents as an array of streams",
                "text object split across two streams",
                "hex strings and TJ arrays with kerning numbers"]},
    {"id": "p04-rotated-mixed-pages", "base": "d06-multi-page",
     "covers": ["/Rotate 90 and 180 on single pages", "pages of different sizes",
                "Resources and MediaBox inherited from the Pages node", "nested Pages tree"]},
    {"id": "p05-image-and-blank-pages", "base": "d01-basic",
     "covers": ["a page with only an image (no text layer, like a scan)",
                "a page with no content stream at all", "the text page between them"]},
]


def main() -> None:
    spec = {"documents": DOCUMENTS, "workbooks": WORKBOOKS, "pdf_variants": PDF_VARIANTS}
    with open(os.path.join(HERE, "spec.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(spec, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"Wrote {len(DOCUMENTS)} documents, {len(WORKBOOKS)} workbooks, "
          f"{len(PDF_VARIANTS)} PDF variants to source/spec.json")


if __name__ == "__main__":
    main()
