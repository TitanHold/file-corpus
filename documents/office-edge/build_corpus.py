#!/usr/bin/env python3
"""
build_corpus.py — Build the office-edge document corpus from source/spec.json, using only the
Python standard library (3.12 or later).

Every file is written from its published specification by the code below, not by an office
suite, so nothing here agrees with a reader by construction:

  DOCX  ECMA-376 / ISO/IEC 29500 WordprocessingML     XLSX  ECMA-376 SpreadsheetML
  ODT   OASIS OpenDocument 1.3 text                    ODS   OASIS OpenDocument 1.3 spreadsheet
  PDF   ISO 32000-1 (PDF 1.4, and 1.5 for xref/object streams)
  CSV   RFC 4180 (UTF-8 with BOM, CRLF), one file per sheet

manifest.json is written from the spec, not by reading the outputs back, so it records what
each file is meant to contain.

Usage:  python3 build_corpus.py      (rebuilds formats/ and manifest.json)

Deterministic: fixed timestamps, IDs and entry order. PDFs, CSVs and manifest.json are
byte-identical on every rebuild. DOCX/XLSX/ODT/ODS are zip files whose deflate bytes depend on
the zlib build (stock zlib, zlib-ng, Apple's); their entries are identical, which is what
.github/scripts/compare_rebuild.py checks. PDF FlateDecode streams are encoded by a small
fixed-Huffman deflate encoder below, so they don't depend on zlib at all.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
import shutil
import zipfile
import zlib
from typing import Dict, List, Optional, Tuple
from xml.sax.saxutils import escape, quoteattr

ROOT = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.join(ROOT, "source")
OUT = os.path.join(ROOT, "formats")
ZIP_DATE = (2026, 1, 1, 0, 0, 0)
GENERATOR = "file-corpus documents/office-edge build_corpus.py"

# ================================================================ shared helpers


def para_text(runs: List[Dict]) -> str:
    """Accepted text of a paragraph: deletions dropped, footnote marks contribute nothing."""
    return "".join(r["t"] for r in runs if "del" not in r)


def norm_runs(runs: List[Dict]) -> List[List]:
    """[[text, bold, italic], ...] with deletions dropped and same-format neighbours merged."""
    out: List[List] = []
    for r in runs:
        if "del" in r or not r["t"]:
            continue
        b, i = bool(r.get("b")), bool(r.get("i"))
        if out and out[-1][1] == b and out[-1][2] == i:
            out[-1][0] += r["t"]
        else:
            out.append([r["t"], b, i])
    return out


def cell_paragraphs(text: Optional[str]) -> List[str]:
    return (text or "").split("\n\n")


def zip_write(path: str, entries: List[Tuple[str, bytes]], stored_first: bool = False) -> None:
    """Deterministic zip: fixed dates, attributes and creator system. stored_first stores the
    first entry uncompressed (ODF requires mimetype first and uncompressed)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        for idx, (name, data) in enumerate(entries):
            info = zipfile.ZipInfo(name, date_time=ZIP_DATE)
            info.compress_type = zipfile.ZIP_STORED if (stored_first and idx == 0) else zipfile.ZIP_DEFLATED
            info.create_system = 3  # ZipInfo picks 0 on Windows; fix it so builds match everywhere
            info.external_attr = 0o644 << 16
            z.writestr(info, data)


def xml(s: str) -> bytes:
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + s).encode("utf-8")


def t(s: str) -> str:
    return escape(s)


def a(s: str) -> str:
    return quoteattr(s)


def iso_no_z(stamp: str) -> str:
    return stamp[:-1] if stamp.endswith("Z") else stamp


# ================================================================ DOCX (WordprocessingML)

W_NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"


def core_xml(meta: Dict, keywords_sep: str = "; ") -> bytes:
    parts = [
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:dcmitype="http://purl.org/dc/dcmitype/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">',
        f"<dc:title>{t(meta['title'])}</dc:title>"]
    if meta.get("subject"):
        parts.append(f"<dc:subject>{t(meta['subject'])}</dc:subject>")
    parts.append(f"<dc:creator>{t(meta['author'])}</dc:creator>")
    if meta.get("keywords"):
        parts.append(f"<cp:keywords>{t(keywords_sep.join(meta['keywords']))}</cp:keywords>")
    if meta.get("description"):
        parts.append(f"<dc:description>{t(meta['description'])}</dc:description>")
    if meta.get("language"):
        parts.append(f"<dc:language>{t(meta['language'])}</dc:language>")
    parts += [f"<cp:lastModifiedBy>{t(meta['author'])}</cp:lastModifiedBy>",
              f'<dcterms:created xsi:type="dcterms:W3CDTF">{meta["created"]}</dcterms:created>',
              f'<dcterms:modified xsi:type="dcterms:W3CDTF">{meta["modified"]}</dcterms:modified>',
              "</cp:coreProperties>"]
    return xml("".join(parts))


def app_xml(application: str = GENERATOR) -> bytes:
    return xml('<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
               f"<Application>{t(application)}</Application></Properties>")


def rels_xml(rels: List[Tuple[str, str, str, bool]]) -> bytes:
    """rels: (id, type suffix or full URL, target, external)."""
    out = [f'<Relationships xmlns="{PKG_REL_NS}">']
    for rid, typ, target, external in rels:
        full = typ if typ.startswith("http") else f"{REL_NS}/{typ}"
        ext = ' TargetMode="External"' if external else ""
        out.append(f'<Relationship Id="{rid}" Type="{full}" Target={a(target)}{ext}/>')
    out.append("</Relationships>")
    return xml("".join(out))


def package_rels(main_part: str) -> bytes:
    return rels_xml([
        ("rId1", "officeDocument", main_part, False),
        ("rId2", "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties",
         "docProps/core.xml", False),
        ("rId3", "extended-properties", "docProps/app.xml", False)])


def content_types(overrides: List[Tuple[str, str]]) -> bytes:
    out = [f'<Types xmlns="{CT_NS}">',
           '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
           '<Default Extension="xml" ContentType="application/xml"/>']
    for part, ctype in overrides:
        out.append(f'<Override PartName="/{part}" ContentType="{ctype}"/>')
    out += ['<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>',
            '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>',
            "</Types>"]
    return xml("".join(out))


WML = "application/vnd.openxmlformats-officedocument.wordprocessingml"

DOCX_STYLES = (
    f'<w:styles {W_NS}>'
    '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Calibri" w:cs="Calibri"/>'
    '<w:sz w:val="22"/></w:rPr></w:rPrDefault><w:pPrDefault/></w:docDefaults>'
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
    + "".join(
        f'<w:style w:type="paragraph" w:styleId="Heading{n}"><w:name w:val="heading {n}"/>'
        f'<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:pPr><w:keepNext/><w:outlineLvl w:val="{n - 1}"/></w:pPr>'
        f'<w:rPr><w:b/><w:sz w:val="{36 - 4 * n}"/></w:rPr></w:style>' for n in (1, 2, 3))
    + '<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/>'
    '<w:basedOn w:val="Normal"/><w:pPr><w:ind w:left="720"/></w:pPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="FootnoteText"><w:name w:val="footnote text"/>'
    '<w:basedOn w:val="Normal"/><w:rPr><w:sz w:val="20"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="CommentText"><w:name w:val="annotation text"/><w:basedOn w:val="Normal"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Header"><w:name w:val="header"/><w:basedOn w:val="Normal"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Footer"><w:name w:val="footer"/><w:basedOn w:val="Normal"/></w:style>'
    '<w:style w:type="character" w:default="1" w:styleId="DefaultParagraphFont"><w:name w:val="Default Paragraph Font"/></w:style>'
    '<w:style w:type="character" w:styleId="Hyperlink"><w:name w:val="Hyperlink"/>'
    '<w:rPr><w:color w:val="0563C1"/><w:u w:val="single"/></w:rPr></w:style>'
    '<w:style w:type="character" w:styleId="FootnoteReference"><w:name w:val="footnote reference"/>'
    '<w:rPr><w:vertAlign w:val="superscript"/></w:rPr></w:style>'
    '<w:style w:type="character" w:styleId="CommentReference"><w:name w:val="annotation reference"/></w:style>'
    '<w:style w:type="table" w:default="1" w:styleId="TableNormal"><w:name w:val="Normal Table"/></w:style>'
    '<w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/><w:tblPr><w:tblBorders>'
    + "".join(f'<w:{s} w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
              for s in ("top", "left", "bottom", "right", "insideH", "insideV"))
    + '</w:tblBorders></w:tblPr></w:style></w:styles>')

DOCX_NUMBERING = (
    f'<w:numbering {W_NS}>'
    '<w:abstractNum w:abstractNumId="0"><w:multiLevelType w:val="hybridMultilevel"/>'
    + "".join(f'<w:lvl w:ilvl="{l}"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="{ch}"/>'
              f'<w:lvlJc w:val="left"/><w:pPr><w:ind w:left="{720 * (l + 1)}" w:hanging="360"/></w:pPr></w:lvl>'
              for l, ch in enumerate(("•", "o", "▪")))
    + '</w:abstractNum>'
    '<w:abstractNum w:abstractNumId="1"><w:multiLevelType w:val="hybridMultilevel"/>'
    + "".join(f'<w:lvl w:ilvl="{l}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/><w:lvlText w:val="%{l + 1}."/>'
              f'<w:lvlJc w:val="left"/><w:pPr><w:ind w:left="{720 * (l + 1)}" w:hanging="360"/></w:pPr></w:lvl>'
              for l, fmt in enumerate(("decimal", "lowerLetter", "lowerRoman")))
    + '</w:abstractNum>'
    '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>'
    '<w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num></w:numbering>')


class DocxWriter:
    def __init__(self, d: Dict):
        self.d = d
        self.date = d["meta"]["modified"]
        self.rev_id = 0
        self.footnotes: List[str] = []
        self.comments: List[Dict] = []
        self.links: List[str] = []

    def _rpr(self, r: Dict, style: Optional[str] = None) -> str:
        inner = (f'<w:rStyle w:val="{style}"/>' if style else "") + ("<w:b/>" if r.get("b") else "") + ("<w:i/>" if r.get("i") else "")
        return f"<w:rPr>{inner}</w:rPr>" if inner else ""

    def _text_run(self, r: Dict, style: Optional[str] = None, tag: str = "w:t") -> str:
        pieces = []
        for k, line in enumerate(r["t"].split("\n")):
            if k:
                pieces.append("<w:br/>")
            for j, seg in enumerate(line.split("\t")):
                if j:
                    pieces.append("<w:tab/>")
                if seg:
                    pieces.append(f'<{tag} xml:space="preserve">{t(seg)}</{tag}>')
        return f"<w:r>{self._rpr(r, style)}{''.join(pieces)}</w:r>"

    def _rev(self, kind: str, author: str, inner: str) -> str:
        self.rev_id += 1
        return f'<w:{kind} w:id="{self.rev_id}" w:author={a(author)} w:date="{self.date}">{inner}</w:{kind}>'

    def runs(self, runs: List[Dict]) -> str:
        out = []
        for r in runs:
            if "footnote" in r:
                self.footnotes.append(r["footnote"])
                out.append('<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr>'
                           f'<w:footnoteReference w:id="{len(self.footnotes)}"/></w:r>')
            elif "del" in r:
                out.append(self._rev("del", r["del"], self._text_run(r, tag="w:delText")))
            elif "ins" in r:
                out.append(self._rev("ins", r["ins"], self._text_run(r)))
            elif "link" in r:
                self.links.append(r["link"])
                out.append(f'<w:hyperlink r:id="rIdLink{len(self.links)}" w:history="1">'
                           f'{self._text_run(r, "Hyperlink")}</w:hyperlink>')
            elif "comment" in r:
                cid = len(self.comments)
                self.comments.append(r["comment"])
                out.append(f'<w:commentRangeStart w:id="{cid}"/>{self._text_run(r)}<w:commentRangeEnd w:id="{cid}"/>'
                           f'<w:r><w:rPr><w:rStyle w:val="CommentReference"/></w:rPr><w:commentReference w:id="{cid}"/></w:r>')
            else:
                out.append(self._text_run(r))
        return "".join(out)

    def para(self, runs: List[Dict], ppr: str = "") -> str:
        return f"<w:p>{'<w:pPr>' + ppr + '</w:pPr>' if ppr else ''}{self.runs(runs)}</w:p>"

    def table(self, blk: Dict) -> str:
        rows, merges = blk["rows"], blk["merges"]
        ncols = len(rows[0])
        origin = {(m[0], m[1]): m for m in merges}
        covered = {}
        for m in merges:
            for rr in range(m[0], m[0] + m[2]):
                for cc in range(m[1], m[1] + m[3]):
                    if (rr, cc) != (m[0], m[1]):
                        covered[(rr, cc)] = m
        out = ['<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/><w:tblW w:w="0" w:type="auto"/>'
               '<w:tblLook w:val="04A0" w:firstRow="1" w:lastRow="0" w:firstColumn="1" w:lastColumn="0" w:noHBand="0" w:noVBand="1"/>'
               "</w:tblPr><w:tblGrid>" + f'<w:gridCol w:w="{9360 // ncols}"/>' * ncols + "</w:tblGrid>"]
        for r, row in enumerate(rows):
            out.append("<w:tr>")
            for c, text in enumerate(row):
                width = f'<w:tcW w:w="{9360 // ncols}" w:type="dxa"/>'
                if (r, c) in covered:
                    m = covered[(r, c)]
                    if r > m[0] and c == m[1]:  # first column of a vertically continued merge
                        span = f'<w:gridSpan w:val="{m[3]}"/>' if m[3] > 1 else ""
                        out.append(f"<w:tc><w:tcPr>{width}{span}<w:vMerge/></w:tcPr><w:p/></w:tc>")
                    continue
                pr = width
                if (r, c) in origin:
                    m = origin[(r, c)]
                    pr += (f'<w:gridSpan w:val="{m[3]}"/>' if m[3] > 1 else "") + ('<w:vMerge w:val="restart"/>' if m[2] > 1 else "")
                paras = "".join(self.para([{"t": p}]) if p else "<w:p/>" for p in cell_paragraphs(text))
                out.append(f"<w:tc><w:tcPr>{pr}</w:tcPr>{paras}</w:tc>")
            out.append("</w:tr>")
        out.append("</w:tbl>")
        return "".join(out)

    def body(self) -> str:
        out = []
        for blk in self.d["blocks"]:
            k = blk["kind"]
            if k == "heading":
                out.append(self.para(blk["runs"], f'<w:pStyle w:val="Heading{blk["level"]}"/>'))
            elif k == "paragraph":
                out.append(self.para(blk["runs"]))
            elif k == "list_item":
                num = 1 if blk["list"] == "bullet" else 2
                out.append(self.para(blk["runs"], '<w:pStyle w:val="ListParagraph"/>'
                                     f'<w:numPr><w:ilvl w:val="{blk["level"]}"/><w:numId w:val="{num}"/></w:numPr>'))
            elif k == "table":
                out.append(self.table(blk))
                out.append("<w:p/>")  # Word needs a paragraph between a table and what follows
            elif k == "page_break":
                out.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
        if not self.d["blocks"]:
            out.append("<w:p/>")  # every Word body holds at least one paragraph
        return "".join(out)

    def build(self) -> List[Tuple[str, bytes]]:
        d = self.d
        body = self.body()
        w, h = (11906, 16838) if d["page"] == "a4" else (12240, 15840)
        refs = ""
        rels = [("rIdStyles", "styles", "styles.xml", False), ("rIdNumbering", "numbering", "numbering.xml", False)]
        overrides = [("word/document.xml", f"{WML}.document.main+xml"), ("word/styles.xml", f"{WML}.styles+xml"),
                     ("word/numbering.xml", f"{WML}.numbering+xml")]
        parts: List[Tuple[str, bytes]] = []
        for kind, text in (("header", d["header"]), ("footer", d["footer"])):
            if text:
                tag = "hdr" if kind == "header" else "ftr"
                style = kind.capitalize()
                parts.append((f"word/{kind}1.xml", xml(f'<w:{tag} {W_NS}><w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>'
                                                       f'<w:r><w:t xml:space="preserve">{t(text)}</w:t></w:r></w:p></w:{tag}>')))
                rels.append((f"rId{style}", kind, f"{kind}1.xml", False))
                overrides.append((f"word/{kind}1.xml", f"{WML}.{kind}+xml"))
                refs += f'<w:{kind}Reference w:type="default" r:id="rId{style}"/>'
        if self.footnotes:
            notes = ['<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>',
                     '<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>']
            for n, text in enumerate(self.footnotes, 1):
                notes.append(f'<w:footnote w:id="{n}"><w:p><w:pPr><w:pStyle w:val="FootnoteText"/></w:pPr>'
                             '<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteRef/></w:r>'
                             f'<w:r><w:t xml:space="preserve"> {t(text)}</w:t></w:r></w:p></w:footnote>')
            parts.append(("word/footnotes.xml", xml(f"<w:footnotes {W_NS}>{''.join(notes)}</w:footnotes>")))
            rels.append(("rIdFootnotes", "footnotes", "footnotes.xml", False))
            overrides.append(("word/footnotes.xml", f"{WML}.footnotes+xml"))
        if self.comments:
            cs = "".join(f'<w:comment w:id="{n}" w:author={a(c["author"])} w:date="{c["date"]}" w:initials="{"".join(x[0] for x in c["author"].split())}">'
                         '<w:p><w:pPr><w:pStyle w:val="CommentText"/></w:pPr>'
                         '<w:r><w:rPr><w:rStyle w:val="CommentReference"/></w:rPr><w:annotationRef/></w:r>'
                         f'<w:r><w:t xml:space="preserve">{t(c["text"])}</w:t></w:r></w:p></w:comment>'
                         for n, c in enumerate(self.comments))
            parts.append(("word/comments.xml", xml(f"<w:comments {W_NS}>{cs}</w:comments>")))
            rels.append(("rIdComments", "comments", "comments.xml", False))
            overrides.append(("word/comments.xml", f"{WML}.comments+xml"))
        for n, url in enumerate(self.links, 1):
            rels.append((f"rIdLink{n}", "hyperlink", url, True))
        sect = (f"<w:sectPr>{refs}<w:pgSz w:w=\"{w}\" w:h=\"{h}\"/>"
                '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>'
                "</w:sectPr>")
        document = xml(f"<w:document {W_NS}><w:body>{body}{sect}</w:body></w:document>")
        return ([("[Content_Types].xml", content_types(overrides)), ("_rels/.rels", package_rels("word/document.xml")),
                 ("docProps/core.xml", core_xml(d["meta"])), ("docProps/app.xml", app_xml()),
                 ("word/document.xml", document), ("word/_rels/document.xml.rels", rels_xml(rels)),
                 ("word/styles.xml", xml(DOCX_STYLES)), ("word/numbering.xml", xml(DOCX_NUMBERING))] + parts)


def write_docx(d: Dict) -> str:
    rel = f"docx/{d['id']}.docx"
    zip_write(os.path.join(OUT, rel), DocxWriter(d).build())
    return rel


# ================================================================ ODF (ODT and ODS)

ODF_NS = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
          'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
          'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
          'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
          'xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0" '
          'xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:dc="http://purl.org/dc/elements/1.1/" '
          'xmlns:meta="urn:oasis:names:tc:opendocument:xmlns:meta:1.0" '
          'xmlns:number="urn:oasis:names:tc:opendocument:xmlns:datastyle:1.0" '
          'xmlns:of="urn:oasis:names:tc:opendocument:xmlns:of:1.2" '
          'xmlns:calcext="urn:org:documentfoundation:names:experimental:calc:xmlns:calcext:1.0"')
ODT_MIME = "application/vnd.oasis.opendocument.text"
ODS_MIME = "application/vnd.oasis.opendocument.spreadsheet"


def odf_meta(meta: Dict) -> bytes:
    p = [f'<office:document-meta {ODF_NS} office:version="1.3"><office:meta>',
         f"<meta:generator>{t(GENERATOR)}</meta:generator>", f"<dc:title>{t(meta['title'])}</dc:title>"]
    if meta.get("subject"):
        p.append(f"<dc:subject>{t(meta['subject'])}</dc:subject>")
    if meta.get("description"):
        p.append(f"<dc:description>{t(meta['description'])}</dc:description>")
    p.append(f"<meta:initial-creator>{t(meta['author'])}</meta:initial-creator><dc:creator>{t(meta['author'])}</dc:creator>")
    p.append(f"<meta:creation-date>{meta['created']}</meta:creation-date><dc:date>{meta['modified']}</dc:date>")
    p += [f"<meta:keyword>{t(k)}</meta:keyword>" for k in meta.get("keywords", [])]
    if meta.get("language"):
        p.append(f"<dc:language>{t(meta['language'])}</dc:language>")
    p.append("</office:meta></office:document-meta>")
    return xml("".join(p))


def odf_package(path: str, mime: str, content: str, styles: str, meta: Dict) -> None:
    manifest = ('<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.3">'
                f'<manifest:file-entry manifest:full-path="/" manifest:version="1.3" manifest:media-type="{mime}"/>'
                + "".join(f'<manifest:file-entry manifest:full-path="{n}" manifest:media-type="text/xml"/>'
                          for n in ("content.xml", "styles.xml", "meta.xml"))
                + "</manifest:manifest>")
    zip_write(path, [("mimetype", mime.encode("ascii")), ("content.xml", xml(content)), ("styles.xml", xml(styles)),
                     ("meta.xml", odf_meta(meta)), ("META-INF/manifest.xml", xml(manifest))], stored_first=True)


def odf_text(s: str, before: str = "", after: str = "") -> str:
    """Escape text for an ODF paragraph. ODF collapses white space, so, as LibreOffice writes
    it, the first space after a word stays literal and the rest of the run becomes <text:s/>;
    a run at the start or end of the paragraph is all <text:s/>. Tab and line break become
    elements. before/after: the paragraph text around s, which decides what 'start' means."""
    out = []
    full = before + s + after
    base = len(before)
    for j, ch in enumerate(s):
        k = base + j
        if ch == " ":
            after_word = k > 0 and full[k - 1] not in " \t\n"
            not_trailing = full[k:].strip(" ") != ""
            if after_word and not_trailing:
                out.append(" ")
            elif out and out[-1].startswith("<text:s"):
                n = int(re.search(r'c="(\d+)"', out[-1]).group(1)) if "c=" in out[-1] else 1
                out[-1] = f'<text:s text:c="{n + 1}"/>'
            else:
                out.append("<text:s/>")
        elif ch == "\t":
            out.append("<text:tab/>")
        elif ch == "\n":
            out.append("<text:line-break/>")
        else:
            out.append(t(ch))
    return "".join(out)


ODT_AUTO_STYLES = (
    '<style:style style:name="T_b" style:family="text"><style:text-properties fo:font-weight="bold"/></style:style>'
    '<style:style style:name="T_i" style:family="text"><style:text-properties fo:font-style="italic"/></style:style>'
    '<style:style style:name="T_bi" style:family="text"><style:text-properties fo:font-weight="bold" fo:font-style="italic"/></style:style>'
    '<style:style style:name="PB_P" style:family="paragraph" style:parent-style-name="Standard">'
    '<style:paragraph-properties fo:break-before="page"/></style:style>'
    + "".join(f'<style:style style:name="PB_H{n}" style:family="paragraph" style:parent-style-name="Heading_20_{n}">'
              '<style:paragraph-properties fo:break-before="page"/></style:style>' for n in (1, 2, 3))
    + '<text:list-style style:name="L_bullet">'
    + "".join(f'<text:list-level-style-bullet text:level="{l}" text:bullet-char="{ch}"/>'
              for l, ch in ((1, "•"), (2, "◦"), (3, "▪")))
    + '</text:list-style><text:list-style style:name="L_number">'
    + "".join(f'<text:list-level-style-number text:level="{l}" style:num-suffix="." style:num-format="{f}"/>'
              for l, f in ((1, "1"), (2, "a"), (3, "i")))
    + "</text:list-style>")


def odt_styles(d: Dict) -> str:
    w, h = ("21cm", "29.7cm") if d["page"] == "a4" else ("8.5in", "11in")
    hf = ""
    if d["header"]:
        hf += f'<style:header><text:p text:style-name="Header">{odf_text(d["header"])}</text:p></style:header>'
    if d["footer"]:
        hf += f'<style:footer><text:p text:style-name="Footer">{odf_text(d["footer"])}</text:p></style:footer>'
    return (f'<office:document-styles {ODF_NS} office:version="1.3"><office:styles>'
            '<style:style style:name="Standard" style:family="paragraph" style:class="text"/>'
            + "".join(f'<style:style style:name="Heading_20_{n}" style:display-name="Heading {n}" style:family="paragraph" '
                      f'style:parent-style-name="Standard" style:default-outline-level="{n}" style:class="text">'
                      f'<style:text-properties fo:font-size="{20 - 2 * n}pt" fo:font-weight="bold"/></style:style>'
                      for n in (1, 2, 3))
            + '<style:style style:name="Footnote" style:family="paragraph" style:parent-style-name="Standard" style:class="extra"/>'
            '<style:style style:name="Header" style:family="paragraph" style:parent-style-name="Standard" style:class="extra"/>'
            '<style:style style:name="Footer" style:family="paragraph" style:parent-style-name="Standard" style:class="extra"/>'
            '</office:styles><office:automatic-styles><style:page-layout style:name="pm1">'
            f'<style:page-layout-properties fo:page-width="{w}" fo:page-height="{h}" fo:margin-top="1in" '
            'fo:margin-bottom="1in" fo:margin-left="1in" fo:margin-right="1in"/></style:page-layout></office:automatic-styles>'
            f'<office:master-styles><style:master-page style:name="Standard" style:page-layout-name="pm1">{hf}</style:master-page>'
            "</office:master-styles></office:document-styles>")


class OdtWriter:
    def __init__(self, d: Dict):
        self.d = d
        self.changes: List[str] = []
        self.notes = 0
        self.comments = 0

    def _info(self, author: str) -> str:
        return (f"<office:change-info><dc:creator>{t(author)}</dc:creator>"
                f"<dc:date>{iso_no_z(self.d['meta']['modified'])}</dc:date></office:change-info>")

    def runs(self, runs: List[Dict]) -> str:
        text = para_text(runs)
        pos = 0
        out = []
        for r in runs:
            if "del" in r:
                cid = f"ct{len(self.changes) + 1}"
                self.changes.append(f'<text:changed-region xml:id="{cid}" text:id="{cid}"><text:deletion>{self._info(r["del"])}'
                                    f"<text:p>{odf_text(r['t'])}</text:p></text:deletion></text:changed-region>")
                out.append(f'<text:change text:change-id="{cid}"/>')
                continue
            if "footnote" in r:
                self.notes += 1
                out.append(f'<text:note text:id="ftn{self.notes}" text:note-class="footnote">'
                           f"<text:note-citation>{self.notes}</text:note-citation><text:note-body>"
                           f'<text:p text:style-name="Footnote">{odf_text(r["footnote"])}</text:p></text:note-body></text:note>')
                continue
            body = odf_text(r["t"], text[:pos], text[pos + len(r["t"]):])
            pos += len(r["t"])
            style = {(True, False): "T_b", (False, True): "T_i", (True, True): "T_bi"}.get((bool(r.get("b")), bool(r.get("i"))))
            if style:
                body = f'<text:span text:style-name="{style}">{body}</text:span>'
            if "link" in r:
                body = f'<text:a xlink:type="simple" xlink:href={a(r["link"])}>{body}</text:a>'
            if "ins" in r:
                cid = f"ct{len(self.changes) + 1}"
                self.changes.append(f'<text:changed-region xml:id="{cid}" text:id="{cid}"><text:insertion>{self._info(r["ins"])}'
                                    "</text:insertion></text:changed-region>")
                body = f'<text:change-start text:change-id="{cid}"/>{body}<text:change-end text:change-id="{cid}"/>'
            if "comment" in r:
                self.comments += 1
                c = r["comment"]
                name = f"__Annotation__{self.comments}"
                body = (f'<office:annotation office:name="{name}"><dc:creator>{t(c["author"])}</dc:creator>'
                        f'<dc:date>{iso_no_z(c["date"])}</dc:date><text:p>{odf_text(c["text"])}</text:p></office:annotation>'
                        f'{body}<office:annotation-end office:name="{name}"/>')
            out.append(body)
        return "".join(out)

    def table(self, blk: Dict, n: int) -> str:
        rows, merges = blk["rows"], blk["merges"]
        origin = {(m[0], m[1]): m for m in merges}
        out = [f'<table:table table:name="Table{n}"><table:table-column table:number-columns-repeated="{len(rows[0])}"/>']
        for r, row in enumerate(rows):
            out.append("<table:table-row>")
            for c, text in enumerate(row):
                if text is None:
                    out.append("<table:covered-table-cell/>")
                    continue
                span = ""
                if (r, c) in origin:
                    m = origin[(r, c)]
                    span = (f' table:number-columns-spanned="{m[3]}"' if m[3] > 1 else "") + \
                           (f' table:number-rows-spanned="{m[2]}"' if m[2] > 1 else "")
                paras = "".join(f"<text:p>{odf_text(p)}</text:p>" for p in cell_paragraphs(text))
                out.append(f'<table:table-cell office:value-type="string"{span}>{paras}</table:table-cell>')
            out.append("</table:table-row>")
        out.append("</table:table>")
        return "".join(out)

    def lists(self, items: List[Dict]) -> str:
        """Consecutive list items of one kind -> nested text:list elements."""
        style = "L_bullet" if items[0]["list"] == "bullet" else "L_number"

        def build(idx: int, level: int, top: bool) -> Tuple[str, int]:
            out = [f'<text:list text:style-name="{style}">' if top else "<text:list>"]
            while idx < len(items) and items[idx]["level"] >= level:
                it = items[idx]
                out.append(f"<text:list-item><text:p>{self.runs(it['runs'])}</text:p>")
                idx += 1
                if idx < len(items) and items[idx]["level"] > level:
                    inner, idx = build(idx, level + 1, False)
                    out.append(inner)
                out.append("</text:list-item>")
            out.append("</text:list>")
            return "".join(out), idx

        return build(0, 0, True)[0]

    def body(self) -> str:
        out, blocks, i, tables, brk = [], self.d["blocks"], 0, 0, False
        while i < len(blocks):
            blk = blocks[i]
            k = blk["kind"]
            if k == "page_break":
                brk = True
                i += 1
                continue
            if k == "list_item":
                j = i
                while j < len(blocks) and blocks[j]["kind"] == "list_item" and blocks[j]["list"] == blk["list"]:
                    j += 1
                out.append(self.lists(blocks[i:j]))
                i = j
                continue
            if k == "heading":
                style = f"PB_H{blk['level']}" if brk else f"Heading_20_{blk['level']}"
                out.append(f'<text:h text:style-name="{style}" text:outline-level="{blk["level"]}">{self.runs(blk["runs"])}</text:h>')
            elif k == "paragraph":
                style = "PB_P" if brk else "Standard"
                out.append(f'<text:p text:style-name="{style}">{self.runs(blk["runs"])}</text:p>')
            elif k == "table":
                tables += 1
                out.append(self.table(blk, tables))
            brk = False
            i += 1
        return "".join(out)

    def content(self) -> str:
        body = self.body()
        tracked = f"<text:tracked-changes>{''.join(self.changes)}</text:tracked-changes>" if self.changes else ""
        return (f'<office:document-content {ODF_NS} office:version="1.3"><office:automatic-styles>{ODT_AUTO_STYLES}'
                f"</office:automatic-styles><office:body><office:text>{tracked}{body}</office:text></office:body>"
                "</office:document-content>")


def write_odt(d: Dict) -> str:
    rel = f"odt/{d['id']}.odt"
    odf_package(os.path.join(OUT, rel), ODT_MIME, OdtWriter(d).content(), odt_styles(d), d["meta"])
    return rel


# ================================================================ PDF

class Name(str):
    pass


class Ref(int):
    pass


class Hex(bytes):
    pass


class Raw(bytes):
    """Already-serialised PDF bytes."""


class Stream:
    def __init__(self, d: Dict, data: bytes):
        self.d, self.data = d, data


def pdf_literal(b: bytes) -> bytes:
    out = bytearray(b"(")
    for ch in b:
        if ch in b"()\\":
            out += b"\\" + bytes([ch])
        elif 32 <= ch < 127:
            out.append(ch)
        else:
            out += b"\\%03o" % ch
    return bytes(out + b")")


def pdf_text_string(s: str) -> bytes:
    """Info-dictionary text string: PDFDocEncoding for ASCII, else UTF-16BE with a BOM."""
    if all(32 <= ord(c) < 127 for c in s):
        return pdf_literal(s.encode("ascii"))
    return b"<" + ("﻿" + s).encode("utf-16-be").hex().upper().encode() + b">"


def ser(o) -> bytes:
    if isinstance(o, Raw):
        return bytes(o)
    if isinstance(o, Ref):
        return b"%d 0 R" % o
    if isinstance(o, bool):
        return b"true" if o else b"false"
    if isinstance(o, Name):
        return b"/" + o.encode("ascii")
    if isinstance(o, Hex):
        return b"<" + o.hex().upper().encode() + b">"
    if isinstance(o, bytes):
        return pdf_literal(o)
    if isinstance(o, int):
        return b"%d" % o
    if isinstance(o, float):
        return (b"%.4f" % o).rstrip(b"0").rstrip(b".")
    if isinstance(o, list):
        return b"[" + b" ".join(ser(x) for x in o) + b"]"
    if isinstance(o, dict):
        return b"<<" + b"".join(b"/" + k.encode() + b" " + ser(v) for k, v in o.items()) + b">>"
    if o is None:
        return b"null"
    if isinstance(o, Stream):
        d = dict(o.d)
        d["Length"] = len(o.data)
        return ser(d) + b"\nstream\n" + o.data + b"\nendstream"
    raise TypeError(type(o))


def fixed_huffman_deflate(data: bytes) -> bytes:
    """zlib stream of one fixed-Huffman deflate block, literals only (RFC 1950/1951). Valid
    FlateDecode data whose bytes depend only on the input, not on the zlib build."""
    bits: List[int] = []

    def put(value: int, n: int, msb_first: bool) -> None:
        rng = range(n - 1, -1, -1) if msb_first else range(n)
        bits.extend((value >> k) & 1 for k in rng)

    put(1, 1, False)  # BFINAL
    put(1, 2, False)  # BTYPE = 01, fixed Huffman
    for byte in data:
        if byte < 144:
            put(0x30 + byte, 8, True)
        else:
            put(0x190 + byte - 144, 9, True)
    put(0, 7, True)  # end of block (256)
    out = bytearray()
    for k in range(0, len(bits), 8):
        out.append(sum(b << j for j, b in enumerate(bits[k:k + 8])))
    return b"\x78\x01" + bytes(out) + zlib.adler32(data).to_bytes(4, "big")


PAGE_SIZES = {"letter": (612, 792), "a4": (595, 842), "a3": (842, 1191)}
STD_FONTS = {(False, False): "F1", (True, False): "F2", (False, True): "F3", (True, True): "F4"}
STD_FONT_NAMES = {"F1": "Helvetica", "F2": "Helvetica-Bold", "F3": "Helvetica-Oblique", "F4": "Helvetica-BoldOblique"}
STYLE = {"body": (11, 14), "h1": (18, 26), "h2": (14, 20), "h3": (12, 17), "small": (9, 12)}


class Layout:
    """Lays a document out as lines on pages. Each line is (x, y, size, [(text, bold, italic)])
    and becomes one BT..ET text object. The line strings are the PDF's ground truth."""

    def __init__(self, d: Dict, page: str):
        self.d = d
        self.w, self.h = PAGE_SIZES[page]
        self.pages: List[Dict] = []
        self.footnotes: List[str] = []
        self.new_page()

    def new_page(self) -> None:
        self.pages.append({"lines": [], "links": [], "comments": []})
        self.y = self.h - 72
        if self.d["header"]:
            self.pages[-1]["lines"].append((72, self.h - 40, 9, [(self.d["header"], False, False)]))

    def finish_page(self) -> None:
        if self.d["footer"]:
            self.pages[-1]["lines"].append((72, 36, 9, [(self.d["footer"], False, False)]))

    def wrap_limit(self, size: int, indent: int) -> int:
        return int((self.w - 144 - indent) / (size * 0.55))

    def emit(self, segs: List[Tuple[str, bool, bool]], style: str, indent: int = 0,
             link: Optional[str] = None, comment: Optional[Dict] = None) -> None:
        size, lead = STYLE[style]
        chars = [(ch, b, i) for text, b, i in segs for ch in text.replace("\t", "    ")]
        limit = self.wrap_limit(size, indent)
        lines: List[List] = []
        cur: List = []
        for ch in chars + [("\n", False, False)]:
            if ch[0] == "\n":
                lines.append(cur)
                cur = []
                continue
            cur.append(ch)
            if len(cur) > limit:
                text = "".join(c[0] for c in cur)
                cut = text.rfind(" ", 0, limit + 1)
                if cut <= 0:
                    cut = limit
                    lines.append(cur[:cut])
                    cur = cur[cut:]
                else:
                    lines.append(cur[:cut])
                    cur = cur[cut + 1:]
        first_page = len(self.pages) - 1
        for ln in lines:
            if self.y - lead < 60:
                self.finish_page()
                self.new_page()
            self.y -= lead
            grouped: List[List] = []
            for ch, b, i in ln:
                if grouped and grouped[-1][1] == b and grouped[-1][2] == i:
                    grouped[-1][0] += ch
                else:
                    grouped.append([ch, b, i])
            self.pages[-1]["lines"].append((72 + indent, self.y, size, [tuple(g) for g in grouped]))
        if link:
            self.pages[-1]["links"].append((link, [72 + indent, self.y - 2, self.w - 72, self.y + size]))
        if comment:
            self.pages[first_page]["comments"].append(comment)
        self.y -= 4

    def run(self) -> "Layout":
        numbers: Dict[int, int] = {}
        for blk in self.d["blocks"]:
            k = blk["kind"]
            if k != "list_item":
                numbers = {}
            if k == "page_break":
                self.finish_page()
                self.new_page()
                continue
            if k == "table":
                for row in blk["rows"]:
                    cells = [" ".join(p for p in cell_paragraphs(c) if p) for c in row if c is not None]
                    self.emit([(" | ".join(cells).rstrip(), False, False)], "body")
                continue
            segs: List[Tuple[str, bool, bool]] = []
            link = comment = None
            for r in blk["runs"]:
                if "del" in r:
                    continue
                if "footnote" in r:
                    self.footnotes.append(r["footnote"])
                    segs.append((f"[{len(self.footnotes)}]", False, False))
                    continue
                segs.append((r["t"], bool(r.get("b")), bool(r.get("i"))))
                link = link or r.get("link")
                comment = comment or r.get("comment")
            if k == "heading":
                self.emit([(s, True, i) for s, _b, i in segs], f"h{blk['level']}")
            elif k == "list_item":
                lvl = blk["level"]
                numbers = {l: n for l, n in numbers.items() if l <= lvl}
                numbers[lvl] = numbers.get(lvl, 0) + 1
                mark = "• " if blk["list"] == "bullet" else f"{numbers[lvl]}. "
                self.emit([(mark, False, False)] + segs, "body", indent=18 * lvl, link=link, comment=comment)
            else:
                self.emit(segs, "body", link=link, comment=comment)
        for n, note in enumerate(self.footnotes, 1):
            self.emit([(f"[{n}] {note}", False, False)], "small")
        self.finish_page()
        return self

    def page_text(self) -> List[List[str]]:
        return [["".join(s[0] for s in ln[3]) for ln in p["lines"]] for p in self.pages]


class PdfDoc:
    """Object table plus serialisation (classic xref table or xref stream + object stream)."""

    def __init__(self):
        self.objs: List = [None]  # index = object number

    def add(self, o) -> Ref:
        self.objs.append(o)
        return Ref(len(self.objs) - 1)

    def reserve(self) -> Ref:
        return self.add(None)

    def set(self, ref: Ref, o) -> None:
        self.objs[ref] = o

    def classic(self, root: Ref, info: Ref, file_id: bytes, version: str = "1.4") -> Tuple[bytes, Dict[int, int], int]:
        out = bytearray(b"%PDF-" + version.encode() + b"\n%\xe2\xe3\xcf\xd3\n")
        offsets: Dict[int, int] = {}
        for n in range(1, len(self.objs)):
            offsets[n] = len(out)
            out += b"%d 0 obj\n" % n + ser(self.objs[n]) + b"\nendobj\n"
        xref = len(out)
        out += b"xref\n0 %d\n0000000000 65535 f \n" % len(self.objs)
        out += b"".join(b"%010d 00000 n \n" % offsets[n] for n in range(1, len(self.objs)))
        out += b"trailer\n" + ser({"Size": len(self.objs), "Root": root, "Info": info,
                                   "ID": [Hex(file_id), Hex(file_id)]}) + b"\nstartxref\n%d\n%%%%EOF\n" % xref
        return bytes(out), offsets, xref

    def with_object_streams(self, root: Ref, info: Ref, file_id: bytes) -> bytes:
        """PDF 1.5: non-stream objects packed into one /ObjStm, cross-reference stream at the end.
        Both streams are left unfiltered, which the spec allows."""
        packed = [n for n in range(1, len(self.objs)) if not isinstance(self.objs[n], Stream)]
        header, body = [], bytearray()
        for n in packed:
            header.append(b"%d %d" % (n, len(body)))
            body += ser(self.objs[n]) + b"\n"
        head = b" ".join(header) + b"\n"
        objstm_num = len(self.objs)
        xref_num = objstm_num + 1
        objstm = Stream({"Type": Name("ObjStm"), "N": len(packed), "First": len(head)}, head + bytes(body))
        out = bytearray(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")
        entries: Dict[int, Tuple[int, int, int]] = {0: (0, 0, 65535)}
        for n in range(1, len(self.objs)):
            if n in packed:
                entries[n] = (2, objstm_num, packed.index(n))
            else:
                entries[n] = (1, len(out), 0)
                out += b"%d 0 obj\n" % n + ser(self.objs[n]) + b"\nendobj\n"
        entries[objstm_num] = (1, len(out), 0)
        out += b"%d 0 obj\n" % objstm_num + ser(objstm) + b"\nendobj\n"
        entries[xref_num] = (1, len(out), 0)
        data = b"".join(bytes([e[0]]) + e[1].to_bytes(4, "big") + e[2].to_bytes(2, "big")
                        for e in (entries[n] for n in range(xref_num + 1)))
        xs = Stream({"Type": Name("XRef"), "Size": xref_num + 1, "W": [1, 4, 2], "Root": root, "Info": info,
                     "ID": [Hex(file_id), Hex(file_id)]}, data)
        xref_at = len(out)
        out += b"%d 0 obj\n" % xref_num + ser(xs) + b"\nendobj\nstartxref\n%d\n%%%%EOF\n" % xref_at
        return bytes(out)


def pdf_date(stamp: str) -> bytes:
    d = dt.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
    return d.strftime("D:%Y%m%d%H%M%SZ").encode()


def info_dict(meta: Dict, title: Optional[str] = None) -> Dict:
    info = {"Title": Raw(pdf_text_string(title or meta["title"])), "Author": Raw(pdf_text_string(meta["author"]))}
    if meta.get("subject"):
        info["Subject"] = Raw(pdf_text_string(meta["subject"]))
    if meta.get("keywords"):
        info["Keywords"] = Raw(pdf_text_string("; ".join(meta["keywords"])))
    info["Creator"] = Raw(pdf_text_string(GENERATOR))
    info["CreationDate"] = pdf_date(meta["created"])
    info["ModDate"] = pdf_date(meta["modified"])
    return info


class Type3Font:
    """Box glyphs, one code per distinct character; text is recoverable only via ToUnicode."""

    def __init__(self, text: str):
        self.codes: Dict[str, int] = {}
        for ch in text:
            if ch not in self.codes:
                self.codes[ch] = len(self.codes) + 1
        if len(self.codes) > 255:
            raise ValueError("Type 3 font holds at most 255 characters")

    def encode(self, s: str) -> bytes:
        return bytes(self.codes[ch] for ch in s)

    def objects(self, pdf: PdfDoc) -> Ref:
        procs = {}
        box = pdf.add(Stream({}, b"600 0 60 0 540 700 d1 60 0 480 700 re f"))
        blank = pdf.add(Stream({}, b"600 0 0 0 0 0 d1"))
        for ch, code in self.codes.items():
            procs[f"g{code}"] = blank if ch.isspace() else box
        n = len(self.codes)
        cmap = ["/CIDInit /ProcSet findresource begin", "12 dict begin", "begincmap",
                "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
                "/CMapName /Adobe-Identity-UCS def", "/CMapType 2 def",
                "1 begincodespacerange", "<01> <FF>", "endcodespacerange"]
        items = sorted(self.codes.items(), key=lambda kv: kv[1])
        for k in range(0, n, 100):
            chunk = items[k:k + 100]
            cmap.append(f"{len(chunk)} beginbfchar")
            cmap += [f"<{code:02X}> <{ch.encode('utf-16-be').hex().upper()}>" for ch, code in chunk]
            cmap.append("endbfchar")
        cmap += ["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"]
        to_unicode = pdf.add(Stream({}, "\n".join(cmap).encode("ascii")))
        diffs: List = [1] + [Name(f"g{code}") for _ch, code in items]
        return pdf.add({"Type": Name("Font"), "Subtype": Name("Type3"), "FontBBox": [0, 0, 600, 700],
                        "FontMatrix": [0.001, 0, 0, 0.001, 0, 0], "CharProcs": procs,
                        "Encoding": {"Type": Name("Encoding"), "Differences": diffs},
                        "FirstChar": 1, "LastChar": n, "Widths": [600] * n, "Resources": {},
                        "ToUnicode": to_unicode})


def content_stream(lines, t3: Optional[Type3Font], hex_strings: bool = False, tj_arrays: bool = False) -> bytes:
    ops = []
    for x, y, size, segs in lines:
        parts = [b"BT"]
        first = True
        for text, b, i in segs:
            font = "F9" if t3 else STD_FONTS[(b, i)]
            data = t3.encode(text) if t3 else text.encode("cp1252")
            parts.append(b"/%s %d Tf" % (font.encode(), size))
            if first:
                parts.append(ser(float(x)) + b" " + ser(float(y)) + b" Td")
                first = False
            if tj_arrays and len(data) > 3:
                mid = len(data) // 2
                pieces = [data[:mid], data[mid:]]
                enc = [ser(Hex(p)) if hex_strings else pdf_literal(p) for p in pieces]
                parts.append(b"[" + enc[0] + b" -12 " + enc[1] + b"] TJ")
            else:
                parts.append((ser(Hex(data)) if hex_strings else pdf_literal(data)) + b" Tj")
        parts.append(b"ET")
        ops.append(b" ".join(parts))
    return b"\n".join(ops) + (b"\n" if ops else b"")


def pdf_from_doc(d: Dict, variant: Optional[Dict] = None) -> Tuple[bytes, Dict]:
    vid = variant["id"] if variant else ""
    page = "a4" if d["page"] == "a4" else "letter"
    lay = Layout(d, page).run()
    pdf = PdfDoc()
    catalog = pdf.reserve()
    pages_ref = pdf.reserve()
    all_text = "".join(s[0] for p in lay.pages for ln in p["lines"] for s in ln[3])
    t3 = Type3Font(all_text) if d["unicode_font"] else None
    if t3:
        fonts = {"F9": t3.objects(pdf)}
    else:
        fonts = {k: pdf.add({"Type": Name("Font"), "Subtype": Name("Type1"), "BaseFont": Name(v),
                             "Encoding": Name("WinAnsiEncoding")}) for k, v in STD_FONT_NAMES.items()}
    resources = {"Font": fonts}
    w, h = PAGE_SIZES[page]
    page_refs: List[Ref] = []
    contents: List[Ref] = []
    expected_pages = lay.page_text()
    mediaboxes = [[0, 0, w, h]] * len(lay.pages)
    rotate = [0] * len(lay.pages)

    def page_dict(p: Dict, content, extra: Optional[Dict] = None) -> Dict:
        pd = {"Type": Name("Page"), "Parent": pages_ref}
        if not (variant and variant["id"] == "p04-rotated-mixed-pages"):
            pd["MediaBox"] = [0, 0, w, h]
            pd["Resources"] = resources
        if content is not None:
            pd["Contents"] = content
        annots = []
        for url, rect in p["links"]:
            annots.append({"Type": Name("Annot"), "Subtype": Name("Link"), "Rect": [float(v) for v in rect],
                           "Border": [0, 0, 0], "A": {"S": Name("URI"), "URI": url.encode("ascii")}})
        for c in p["comments"]:
            annots.append({"Type": Name("Annot"), "Subtype": Name("Text"), "Rect": [float(w - 60), float(h - 100), float(w - 40), float(h - 80)],
                           "Contents": Raw(pdf_text_string(c["text"])), "T": Raw(pdf_text_string(c["author"])),
                           "M": pdf_date(c["date"])})
        if annots:
            pd["Annots"] = annots
        pd.update(extra or {})
        return pd

    if variant and variant["id"] == "p03-flate-split-content":
        for p in lay.pages:
            data = content_stream(p["lines"], t3, hex_strings=True, tj_arrays=True)
            cut = data.index(b" Tf", data.index(b"BT", len(data) // 3)) + 3  # inside a BT..ET object
            s1 = pdf.add(Stream({"Filter": Name("FlateDecode")}, fixed_huffman_deflate(data[:cut] + b"\n")))
            s2 = pdf.add(Stream({"Filter": Name("FlateDecode")}, fixed_huffman_deflate(data[cut:])))
            page_refs.append(pdf.add(page_dict(p, [s1, s2])))
    elif variant and variant["id"] == "p05-image-and-blank-pages":
        img = pdf.add(Stream({"Type": Name("XObject"), "Subtype": Name("Image"), "Width": 8, "Height": 8,
                              "ColorSpace": Name("DeviceGray"), "BitsPerComponent": 8},
                             bytes(((x * 32) ^ (y * 32)) & 0xFF for y in range(8) for x in range(8))))
        res_img = {"XObject": {"Im1": img}}
        s_img = pdf.add(Stream({}, b"q 468 0 0 468 72 200 cm /Im1 Do Q\n"))
        page_refs.append(pdf.add({"Type": Name("Page"), "Parent": pages_ref, "MediaBox": [0, 0, w, h],
                                  "Resources": res_img, "Contents": s_img}))
        s = pdf.add(Stream({}, content_stream(lay.pages[0]["lines"], t3)))
        page_refs.append(pdf.add(page_dict(lay.pages[0], s)))
        page_refs.append(pdf.add({"Type": Name("Page"), "Parent": pages_ref, "MediaBox": [0, 0, w, h], "Resources": {}}))
        expected_pages = [[], expected_pages[0], []]
        mediaboxes = [[0, 0, w, h]] * 3
        rotate = [0, 0, 0]
    else:
        for p in lay.pages:
            s = pdf.add(Stream({}, content_stream(p["lines"], t3)))
            contents.append(s)
            page_refs.append(pdf.add(page_dict(p, s)))

    if variant and variant["id"] == "p04-rotated-mixed-pages":
        # Pages tree: root -> [inner Pages -> [p1, p2], p3]. Resources and MediaBox inherited.
        inner = pdf.reserve()
        for n, ref in enumerate(page_refs):
            pd = pdf.objs[ref]
            pd["Parent"] = inner if n < 2 else pages_ref
            if n == 1:
                pd["Rotate"] = 90
            if n == 2:
                pd["Rotate"] = 180
                pd["MediaBox"] = [0, 0] + list(PAGE_SIZES["a3"])
        pdf.set(inner, {"Type": Name("Pages"), "Parent": pages_ref, "Kids": page_refs[:2], "Count": 2})
        pdf.set(pages_ref, {"Type": Name("Pages"), "Kids": [inner, page_refs[2]], "Count": 3,
                            "MediaBox": [0, 0, w, h], "Resources": resources})
        rotate = [0, 90, 180]
        mediaboxes = [[0, 0, w, h], [0, 0, w, h], [0, 0] + list(PAGE_SIZES["a3"])]
    else:
        pdf.set(pages_ref, {"Type": Name("Pages"), "Kids": page_refs, "Count": len(page_refs)})

    pdf.set(catalog, {"Type": Name("Catalog"), "Pages": pages_ref, "Lang": Raw(pdf_text_string(d["meta"]["language"]))})
    info = pdf.add(info_dict(d["meta"]))
    file_id = hashlib.md5(f"office-edge/{vid or d['id']}".encode()).digest()
    title = d["meta"]["title"]

    if variant and variant["id"] == "p02-xref-stream-objstm":
        data = pdf.with_object_streams(catalog, info, file_id)
    else:
        data, _offsets, xref = pdf.classic(catalog, info, file_id)
        if variant and variant["id"] == "p01-incremental-update":
            # Append an update: new Info with a new title, and page 1's content replaced.
            title = variant["updated_title"]
            first = lay.pages[0]
            new_lines = [(x, y, size, [(title, True, False)] if n == 0 else segs)
                         for n, (x, y, size, segs) in enumerate(first["lines"])]
            expected_pages[0] = [title] + expected_pages[0][1:]
            upd = bytearray(data)
            off_c = len(upd)
            upd += b"%d 0 obj\n" % contents[0] + ser(Stream({}, content_stream(new_lines, t3))) + b"\nendobj\n"
            new_info = len(pdf.objs)
            off_i = len(upd)
            upd += b"%d 0 obj\n" % new_info + ser(info_dict(d["meta"], title)) + b"\nendobj\n"
            x2 = len(upd)
            upd += (b"xref\n0 1\n0000000000 65535 f \n%d 1\n%010d 00000 n \n%d 1\n%010d 00000 n \n"
                    % (contents[0], off_c, new_info, off_i))
            upd += b"trailer\n" + ser({"Size": new_info + 1, "Root": catalog, "Info": Ref(new_info), "Prev": xref,
                                       "ID": [Hex(file_id), Hex(hashlib.md5(b"rev2" + file_id).digest())]})
            upd += b"\nstartxref\n%d\n%%%%EOF\n" % x2
            data = bytes(upd)

    truth = {"pages": expected_pages, "page_count": len(expected_pages), "mediaboxes": mediaboxes, "rotate": rotate,
             "title": title, "author": d["meta"]["author"], "subject": d["meta"].get("subject", ""),
             "keywords": "; ".join(d["meta"].get("keywords", [])), "lang": d["meta"]["language"],
             "links": [{"page": n + 1, "url": url} for n, p in enumerate(lay.pages) for url, _r in p["links"]],
             "comments": [{"page": n + 1, "author": c["author"], "text": c["text"]}
                          for n, p in enumerate(lay.pages) for c in p["comments"]],
             "type3_text": bool(t3)}
    if variant and variant["id"] == "p05-image-and-blank-pages":
        truth["links"] = []
        truth["comments"] = []
    return data, truth


def write_pdf(d: Dict, variant: Optional[Dict] = None) -> Tuple[str, Dict]:
    rel = f"pdf-structure/{variant['id']}.pdf" if variant else f"pdf/{d['id']}.pdf"
    data, truth = pdf_from_doc(d, variant)
    path = os.path.join(OUT, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return rel, truth


# ================================================================ spreadsheets: shared

def col_letters(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def split_ref(ref: str) -> Tuple[int, int]:
    m = re.fullmatch(r"([A-Z]+)(\d+)", ref)
    col = 0
    for ch in m.group(1):
        col = col * 26 + ord(ch) - 64
    return int(m.group(2)), col


def sorted_cells(cells: Dict[str, Dict]) -> List[Tuple[str, Dict]]:
    return sorted(cells.items(), key=lambda kv: split_ref(kv[0]))


def cell_type(c: Dict) -> str:
    for k, name in (("n", "number"), ("s", "string"), ("b", "bool"), ("e", "error"),
                    ("date", "date"), ("time", "time"), ("datetime", "datetime")):
        if k in c:
            return name
    raise ValueError(c)


def cell_value(c: Dict):
    return c[{"number": "n", "string": "s", "bool": "b", "error": "e", "date": "date",
              "time": "time", "datetime": "datetime"}[cell_type(c)]]


def number_text(v) -> str:
    if isinstance(v, int) or (float(v).is_integer() and abs(v) < 1e15):
        return str(int(v))
    return repr(float(v))


def cell_text(c: Dict) -> str:
    """The value as CSV holds it: numbers as shortest round-trip text (no display format),
    TRUE/FALSE, ISO dates and times, error codes as written."""
    ty, v = cell_type(c), cell_value(c)
    if ty == "number":
        return number_text(v)
    if ty == "bool":
        return "TRUE" if v else "FALSE"
    return v


def cell_format(c: Dict) -> Optional[str]:
    ty = cell_type(c)
    return ty if ty in ("date", "time", "datetime") else c.get("fmt")


def serial(c: Dict, date1904: bool):
    ty = cell_type(c)
    if ty == "time":
        hh, mm, ss = map(int, c["time"].split(":"))
        return (hh * 3600 + mm * 60 + ss) / 86400
    stamp = dt.datetime.fromisoformat(c[ty])
    day = stamp.date()
    if date1904:
        days = (day - dt.date(1904, 1, 1)).days
    elif day < dt.date(1900, 3, 1):
        days = (day - dt.date(1899, 12, 31)).days  # serial 60 is Excel's fictional 1900-02-29
    else:
        days = (day - dt.date(1899, 12, 30)).days
    secs = stamp.hour * 3600 + stamp.minute * 60 + stamp.second
    return days + secs / 86400 if secs else days


FORMULA_REF = re.compile(r"(?:'((?:[^']|'')+)'!|([A-Za-z_][A-Za-z0-9_.]*)!)?(\$?[A-Z]{1,3}\$?\d+)(?::(\$?[A-Z]{1,3}\$?\d+))?")


def ods_formula(f: str) -> str:
    """A1-style formula -> OpenFormula as ODF stores it ("of:=[.A1]+[$'Sheet'.B2:.B3]")."""
    def rep(m: re.Match) -> str:
        sheet = m.group(1) if m.group(1) is not None else m.group(2)
        prefix = f"$'{sheet}'" if sheet is not None else ""
        a_ = f"{prefix}.{m.group(3)}"
        return f"[{a_}:.{m.group(4)}]" if m.group(4) else f"[{a_}]"
    out, last = [], 0
    for m in FORMULA_REF.finditer(f):
        if m.start() > 0 and f[m.start() - 1] == '"':
            continue
        out.append(f[last:m.start()])
        out.append(rep(m))
        last = m.end()
    out.append(f[last:])
    return "of:=" + "".join(out).replace(",", ";")


def sheet_extent(s: Dict) -> Tuple[int, int]:
    rows = cols = 0
    for ref in s["cells"]:
        r, c = split_ref(ref)
        rows, cols = max(rows, r), max(cols, c)
    for m in s["merges"]:
        r, c = split_ref(m.split(":")[1])
        rows, cols = max(rows, r), max(cols, c)
    return rows, cols


# ================================================================ XLSX (SpreadsheetML)

SML = "application/vnd.openxmlformats-officedocument.spreadsheetml"
X_NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
# cellXfs index per format; numFmt ids 2, 10 and 21 are built in, 164+ are custom.
XF = {None: 0, "date": 1, "time": 2, "datetime": 3, "percent": 4, "currency": 5, "decimal2": 6, "wrap": 7}
XLSX_STYLES = (
    f'<styleSheet {X_NS}><numFmts count="3"><numFmt numFmtId="164" formatCode="yyyy\\-mm\\-dd"/>'
    '<numFmt numFmtId="165" formatCode="yyyy\\-mm\\-dd\\ hh:mm:ss"/>'
    '<numFmt numFmtId="166" formatCode="&quot;$&quot;#,##0.00"/></numFmts>'
    '<fonts count="3"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font>'
    '<font><i/><sz val="11"/><name val="Calibri"/></font></fonts>'
    '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="8"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    '<xf numFmtId="21" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    '<xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    '<xf numFmtId="10" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    '<xf numFmtId="166" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    '<xf numFmtId="2" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment wrapText="1"/></xf>'
    '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')


def xlsx_num(v) -> str:
    return str(v) if isinstance(v, int) else repr(float(v))


def write_xlsx(w: Dict) -> str:
    shared: List[str] = []  # serialised <si> bodies
    index: Dict[str, int] = {}
    sheets_xml = []
    for s in w["sheets"]:
        rows: Dict[int, List[str]] = {}
        for ref, c in sorted_cells(s["cells"]):
            r, _col = split_ref(ref)
            ty = cell_type(c)
            fmt = cell_format(c)
            style = XF["wrap"] if ty == "string" and "\n" in c["s"] else XF[fmt]
            sattr = f' s="{style}"' if style else ""
            f = f"<f>{t(c['f'])}</f>" if "f" in c else ""
            if ty == "string" and c.get("inline"):
                body = f' t="inlineStr"{sattr}><is><t xml:space="preserve">{t(c["s"])}</t></is>'
            elif ty == "string" and "f" in c:
                body = f' t="str"{sattr}>{f}<v>{t(c["s"])}</v>'
            elif ty == "string":
                if "rich" in c:
                    si = "".join(f"<r><rPr>{'<b/>' if b else ''}{'<i/>' if i else ''}<sz val=\"11\"/><rFont val=\"Calibri\"/></rPr>"
                                 f'<t xml:space="preserve">{t(text)}</t></r>' for text, b, i in c["rich"])
                else:
                    si = f'<t xml:space="preserve">{t(c["s"])}</t>'
                if si not in index:
                    index[si] = len(shared)
                    shared.append(si)
                body = f' t="s"{sattr}><v>{index[si]}</v>'
            elif ty == "number":
                body = f"{sattr}>{f}<v>{xlsx_num(c['n'])}</v>"
            elif ty == "bool":
                body = f' t="b"{sattr}>{f}<v>{1 if c["b"] else 0}</v>'
            elif ty == "error":
                body = f' t="e"{sattr}>{f}<v>{t(c["e"])}</v>'
            else:
                body = f"{sattr}>{f}<v>{xlsx_num(serial(c, w['date1904']))}</v>"
            rows.setdefault(r, []).append(f'<c r="{ref}"{body}</c>')
        nrows, ncols = sheet_extent(s)
        dim = f"A1:{col_letters(ncols)}{nrows}" if nrows else "A1"
        data = "".join(f'<row r="{r}">{"".join(cs)}</row>' for r, cs in sorted(rows.items()))
        merges = (f'<mergeCells count="{len(s["merges"])}">' + "".join(f'<mergeCell ref="{m}"/>' for m in s["merges"])
                  + "</mergeCells>") if s["merges"] else ""
        sheets_xml.append(xml(f'<worksheet {X_NS} xmlns:r="{REL_NS}"><dimension ref="{dim}"/>'
                              f"<sheetData>{data}</sheetData>{merges}</worksheet>"))
    n = len(w["sheets"])
    book = (f'<workbook {X_NS} xmlns:r="{REL_NS}"><workbookPr{" date1904=\"1\"" if w["date1904"] else ""}/>'
            '<bookViews><workbookView activeTab="0"/></bookViews><sheets>'
            + "".join(f'<sheet name={a(s["name"])} sheetId="{k}"{" state=\"hidden\"" if s["hidden"] else ""} r:id="rId{k}"/>'
                      for k, s in enumerate(w["sheets"], 1))
            + "</sheets></workbook>")
    rels = [(f"rId{k}", "worksheet", f"worksheets/sheet{k}.xml", False) for k in range(1, n + 1)]
    rels += [(f"rId{n + 1}", "styles", "styles.xml", False), (f"rId{n + 2}", "sharedStrings", "sharedStrings.xml", False)]
    sst = xml(f'<sst {X_NS} count="{len(shared)}" uniqueCount="{len(shared)}">'
              + "".join(f"<si>{si}</si>" for si in shared) + "</sst>")
    overrides = [("xl/workbook.xml", f"{SML}.sheet.main+xml"), ("xl/styles.xml", f"{SML}.styles+xml"),
                 ("xl/sharedStrings.xml", f"{SML}.sharedStrings+xml")]
    overrides += [(f"xl/worksheets/sheet{k}.xml", f"{SML}.worksheet+xml") for k in range(1, n + 1)]
    meta = {**w["meta"], "subject": "", "keywords": [], "description": "", "language": ""}
    entries = [("[Content_Types].xml", content_types(overrides)), ("_rels/.rels", package_rels("xl/workbook.xml")),
               ("docProps/core.xml", core_xml(meta)), ("docProps/app.xml", app_xml()),
               ("xl/workbook.xml", xml(book)), ("xl/_rels/workbook.xml.rels", rels_xml(rels)),
               ("xl/styles.xml", xml(XLSX_STYLES)), ("xl/sharedStrings.xml", sst)]
    entries += [(f"xl/worksheets/sheet{k}.xml", sx) for k, sx in enumerate(sheets_xml, 1)]
    rel = f"xlsx/{w['id']}.xlsx"
    zip_write(os.path.join(OUT, rel), entries)
    return rel


# ================================================================ ODS

ODS_AUTO_STYLES = (
    '<number:date-style style:name="N_date"><number:year number:style="long"/><number:text>-</number:text>'
    '<number:month number:style="long"/><number:text>-</number:text><number:day number:style="long"/></number:date-style>'
    '<number:time-style style:name="N_time"><number:hours number:style="long"/><number:text>:</number:text>'
    '<number:minutes number:style="long"/><number:text>:</number:text><number:seconds number:style="long"/></number:time-style>'
    '<number:date-style style:name="N_datetime"><number:year number:style="long"/><number:text>-</number:text>'
    '<number:month number:style="long"/><number:text>-</number:text><number:day number:style="long"/>'
    '<number:text> </number:text><number:hours number:style="long"/><number:text>:</number:text>'
    '<number:minutes number:style="long"/><number:text>:</number:text><number:seconds number:style="long"/></number:date-style>'
    '<number:percentage-style style:name="N_percent"><number:number number:decimal-places="2" number:min-integer-digits="1"/>'
    '<number:text>%</number:text></number:percentage-style>'
    '<number:currency-style style:name="N_currency"><number:currency-symbol number:language="en" number:country="US">$</number:currency-symbol>'
    '<number:number number:decimal-places="2" number:min-integer-digits="1" number:grouping="true"/></number:currency-style>'
    '<number:number-style style:name="N_decimal2"><number:number number:decimal-places="2" number:min-integer-digits="1"/></number:number-style>'
    + "".join(f'<style:style style:name="ce_{k}" style:family="table-cell" style:parent-style-name="Default" '
              f'style:data-style-name="N_{k}"/>' for k in ("date", "time", "datetime", "percent", "currency", "decimal2"))
    + '<style:style style:name="T_b" style:family="text"><style:text-properties fo:font-weight="bold"/></style:style>'
    '<style:style style:name="T_i" style:family="text"><style:text-properties fo:font-style="italic"/></style:style>'
    '<style:style style:name="ta_shown" style:family="table" style:master-page-name="Default">'
    '<style:table-properties table:display="true"/></style:style>'
    '<style:style style:name="ta_hidden" style:family="table" style:master-page-name="Default">'
    '<style:table-properties table:display="false"/></style:style>')

ODS_STYLES = (f'<office:document-styles {ODF_NS} office:version="1.3"><office:styles>'
              '<style:style style:name="Default" style:family="table-cell"/></office:styles>'
              '<office:automatic-styles><style:page-layout style:name="pm1"/></office:automatic-styles>'
              '<office:master-styles><style:master-page style:name="Default" style:page-layout-name="pm1"/>'
              "</office:master-styles></office:document-styles>")


def ods_cell(c: Dict, span: str) -> str:
    ty, fmt = cell_type(c), cell_format(c)
    style = f' table:style-name="ce_{fmt}"' if fmt else ""
    f = f" table:formula={a(ods_formula(c['f']))}" if "f" in c else ""
    if ty == "string":
        if "rich" in c:
            ps = ["".join((f'<text:span text:style-name="{"T_b" if b else "T_i"}">{odf_text(x)}</text:span>' if (b or i) else odf_text(x))
                          for x, b, i in c["rich"])]
        else:
            ps = [odf_text(line) for line in c["s"].split("\n")]
        attrs = f' office:value-type="string"' + (' calcext:value-type="string"' if f else "")
        return f"<table:table-cell{style}{f}{attrs}{span}>" + "".join(f"<text:p>{p}</text:p>" for p in ps) + "</table:table-cell>"
    if ty == "error":
        # ODF has no error value type; LibreOffice marks a formula's error result with calcext.
        return (f'<table:table-cell{style}{f} office:value-type="string" office:string-value="" '
                f'calcext:value-type="error"{span}><text:p>{t(c["e"])}</text:p></table:table-cell>')
    if ty == "bool":
        v = "true" if c["b"] else "false"
        return (f'<table:table-cell{style}{f} office:value-type="boolean" office:boolean-value="{v}"{span}>'
                f"<text:p>{v.upper()}</text:p></table:table-cell>")
    if ty in ("date", "datetime"):
        return (f'<table:table-cell{style}{f} office:value-type="date" office:date-value="{c[ty]}"{span}>'
                f"<text:p>{c[ty].replace('T', ' ')}</text:p></table:table-cell>")
    if ty == "time":
        hh, mm, ss = c["time"].split(":")
        return (f'<table:table-cell{style}{f} office:value-type="time" office:time-value="PT{hh}H{mm}M{ss}S"{span}>'
                f"<text:p>{c['time']}</text:p></table:table-cell>")
    v = xlsx_num(c["n"])
    if fmt == "percent":
        return (f'<table:table-cell{style}{f} office:value-type="percentage" office:value="{v}"{span}>'
                f"<text:p>{c['n'] * 100:.2f}%</text:p></table:table-cell>")
    if fmt == "currency":
        return (f'<table:table-cell{style}{f} office:value-type="currency" office:currency="USD" office:value="{v}"{span}>'
                f"<text:p>${c['n']:,.2f}</text:p></table:table-cell>")
    shown = f"{c['n']:.2f}" if fmt == "decimal2" else number_text(c["n"])
    return f'<table:table-cell{style}{f} office:value-type="float" office:value="{v}"{span}><text:p>{shown}</text:p></table:table-cell>'


def write_ods(w: Dict) -> str:
    tables = []
    for s in w["sheets"]:
        nrows, ncols = sheet_extent(s)
        origin, covered = {}, set()
        for m in s["merges"]:
            (r1, c1), (r2, c2) = (split_ref(x) for x in m.split(":"))
            origin[(r1, c1)] = (r2 - r1 + 1, c2 - c1 + 1)
            covered |= {(r, c) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)} - {(r1, c1)}
        cells = {split_ref(ref): c for ref, c in s["cells"].items()}
        style = "ta_hidden" if s["hidden"] else "ta_shown"
        out = [f'<table:table table:name={a(s["name"])} table:style-name="{style}">'
               f'<table:table-column table:number-columns-repeated="{max(ncols, 1)}"/>']
        if not nrows:
            out.append("<table:table-row><table:table-cell/></table:table-row>")
        empty_run = 0
        for r in range(1, nrows + 1):
            row_has = any((r, c) in cells or (r, c) in covered or (r, c) in origin for c in range(1, ncols + 1))
            if not row_has:
                empty_run += 1
                continue
            if empty_run:
                out.append(f'<table:table-row table:number-rows-repeated="{empty_run}">'
                           f'<table:table-cell table:number-columns-repeated="{ncols}"/></table:table-row>')
                empty_run = 0
            out.append("<table:table-row>")
            gap = 0
            last = max(c for c in range(1, ncols + 1) if (r, c) in cells or (r, c) in covered or (r, c) in origin)
            for c in range(1, last + 1):
                if (r, c) in covered:
                    if gap:
                        out.append(f'<table:table-cell table:number-columns-repeated="{gap}"/>' if gap > 1 else "<table:table-cell/>")
                        gap = 0
                    out.append("<table:covered-table-cell/>")
                    continue
                if (r, c) not in cells and (r, c) not in origin:
                    gap += 1
                    continue
                if gap:
                    out.append(f'<table:table-cell table:number-columns-repeated="{gap}"/>' if gap > 1 else "<table:table-cell/>")
                    gap = 0
                span = ""
                if (r, c) in origin:
                    rs, cs = origin[(r, c)]
                    span = (f' table:number-columns-spanned="{cs}"' if cs > 1 else "") + (f' table:number-rows-spanned="{rs}"' if rs > 1 else "")
                out.append(ods_cell(cells[(r, c)], span) if (r, c) in cells else f"<table:table-cell{span}/>")
            out.append("</table:table-row>")
        out.append("</table:table>")
        tables.append("".join(out))
    calc = ('<table:calculation-settings><table:null-date table:date-value="1904-01-01"/></table:calculation-settings>'
            if w["date1904"] else "")
    content = (f'<office:document-content {ODF_NS} office:version="1.3"><office:automatic-styles>{ODS_AUTO_STYLES}'
               f"</office:automatic-styles><office:body><office:spreadsheet>{calc}{''.join(tables)}"
               "</office:spreadsheet></office:body></office:document-content>")
    rel = f"ods/{w['id']}.ods"
    meta = {**w["meta"], "subject": "", "keywords": [], "description": "", "language": ""}
    odf_package(os.path.join(OUT, rel), ODS_MIME, content, ODS_STYLES, meta)
    return rel


# ================================================================ CSV

def write_csv(w: Dict) -> List[str]:
    paths = []
    for k, s in enumerate(w["sheets"], 1):
        nrows, ncols = sheet_extent(s)
        grid = [[""] * ncols for _ in range(nrows)]
        for ref, c in s["cells"].items():
            r, col = split_ref(ref)
            grid[r - 1][col - 1] = cell_text(c)
        buf = io.StringIO()
        csv.writer(buf, lineterminator="\r\n").writerows(grid)
        rel = f"csv/{w['id']}/sheet{k}.csv"
        path = os.path.join(OUT, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8"))
        paths.append(rel)
    return paths


# ================================================================ manifest

def doc_manifest(d: Dict) -> Dict:
    blocks, footnotes, comments, links, deleted, inserted = [], [], [], [], [], []
    for blk in d["blocks"]:
        k = blk["kind"]
        if k == "table":
            blocks.append({"kind": "table", "rows": blk["rows"], "merges": sorted(blk["merges"])})
            continue
        if k == "page_break":
            blocks.append({"kind": "page_break"})
            continue
        e = {"kind": k}
        if k == "heading":
            e["level"] = blk["level"]
        if k == "list_item":
            e["list"], e["level"] = blk["list"], blk["level"]
        e["text"] = para_text(blk["runs"])
        e["runs"] = norm_runs(blk["runs"])
        blocks.append(e)
        for r in blk["runs"]:
            if "footnote" in r:
                footnotes.append(r["footnote"])
            if "comment" in r:
                comments.append({**r["comment"], "anchor": r["t"]})
            if "link" in r:
                links.append({"text": r["t"], "url": r["link"]})
            if "del" in r:
                deleted.append({"author": r["del"], "text": r["t"]})
            if "ins" in r:
                inserted.append({"author": r["ins"], "text": r["t"]})
    return {"id": d["id"], "covers": d["covers"], "meta": d["meta"], "page": d["page"],
            "header": d["header"], "footer": d["footer"], "blocks": blocks, "footnotes": footnotes,
            "comments": comments, "links": links, "deleted": deleted, "inserted": inserted}


def wb_manifest(w: Dict) -> Dict:
    sheets = []
    for k, s in enumerate(w["sheets"], 1):
        cells = []
        for ref, c in sorted_cells(s["cells"]):
            ty = cell_type(c)
            e = {"ref": ref, "type": ty, "value": cell_value(c), "text": cell_text(c), "format": cell_format(c)}
            if ty in ("date", "time", "datetime"):
                e["serial"] = serial(c, w["date1904"])
            if "f" in c:
                e["formula"], e["formula_ods"] = c["f"], ods_formula(c["f"])
            if "rich" in c:
                e["rich"] = c["rich"]
            if c.get("inline"):
                e["inline"] = True
            cells.append(e)
        nrows, ncols = sheet_extent(s)
        sheets.append({"index": k, "name": s["name"], "hidden": s["hidden"], "rows": nrows, "cols": ncols,
                       "merges": s["merges"], "cells": cells})
    return {"id": w["id"], "covers": w["covers"], "meta": w["meta"], "date1904": w["date1904"], "sheets": sheets}


def main() -> None:
    spec = json.load(open(os.path.join(SOURCE, "spec.json"), encoding="utf-8"))
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    docs, books, variants = [], [], []
    by_id = {d["id"]: d for d in spec["documents"]}
    for d in spec["documents"]:
        m = doc_manifest(d)
        pdf_rel, pdf_truth = write_pdf(d)
        m["files"] = {"docx": write_docx(d), "odt": write_odt(d), "pdf": pdf_rel}
        m["pdf"] = pdf_truth
        docs.append(m)
    for v in spec["pdf_variants"]:
        rel, truth = write_pdf(by_id[v["base"]], v)
        variants.append({**{k: v[k] for k in ("id", "base", "covers")}, "file": rel, "pdf": truth})
    for w in spec["workbooks"]:
        m = wb_manifest(w)
        m["files"] = {"xlsx": write_xlsx(w), "ods": write_ods(w), "csv": write_csv(w)}
        books.append(m)
    manifest = {
        "corpus": "office-edge (hand-specified documents and workbooks, spec-built DOCX/ODT/PDF/XLSX/ODS/CSV)",
        "document_count": len(docs), "workbook_count": len(books), "pdf_variant_count": len(variants),
        "file_count": sum(3 for _ in docs) + len(variants) + sum(2 + len(b["files"]["csv"]) for b in books),
        "documents": docs, "pdf_variants": variants, "workbooks": books,
    }
    with open(os.path.join(ROOT, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"Built {len(docs)} documents, {len(variants)} PDF variants and {len(books)} workbooks "
          f"({manifest['file_count']} files) into {OUT}")


if __name__ == "__main__":
    main()
