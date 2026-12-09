#!/usr/bin/env python3
"""
verify_corpus.py — Read every file of the office-edge corpus back with readers written here
from the format specifications (zipfile + xml.etree for DOCX/XLSX/ODT/ODS, a small PDF parser,
the csv module), and check what they recover against manifest.json, which records what each
file is meant to contain. Prints one OK/BAD line per format, then ALL OK, and exits non-zero
on any mismatch. Standard library only (Python 3.12 or later).

None of these readers shares code with build_corpus.py, so a writer bug can't hide behind a
reader making the same mistake. Packaging is checked structurally as well: content types and
relationship targets for OOXML, the uncompressed leading mimetype entry for ODF, and every PDF
cross-reference offset.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import re
import sys
import zipfile
import zlib
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.abspath(__file__))
F = os.path.join(ROOT, "formats")
MAN = json.load(open(os.path.join(ROOT, "manifest.json"), encoding="utf-8"))

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
PR = "{http://schemas.openxmlformats.org/package/2006/relationships}"
CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
X = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
DC = "{http://purl.org/dc/elements/1.1/}"
DCT = "{http://purl.org/dc/terms/}"
CP = "{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}"
O = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
S = "{urn:oasis:names:tc:opendocument:xmlns:style:1.0}"
TX = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
TB = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
FO = "{urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0}"
XL = "{http://www.w3.org/1999/xlink}"
META = "{urn:oasis:names:tc:opendocument:xmlns:meta:1.0}"
NUM = "{urn:oasis:names:tc:opendocument:xmlns:datastyle:1.0}"
CALCEXT = "{urn:org:documentfoundation:names:experimental:calc:xmlns:calcext:1.0}"
MF = "{urn:oasis:names:tc:opendocument:xmlns:manifest:1.0}"


def path(rel: str) -> str:
    return os.path.join(F, *rel.split("/"))


def diff(label: str, got, want) -> List[str]:
    return [] if got == want else [f"{label}: got {got!r}, expected {want!r}"]


def on(el: Optional[ET.Element], attr: str = W + "val") -> bool:
    """OOXML toggle property: present and not switched off."""
    return el is not None and el.get(attr, "true") not in ("0", "false", "off")


# ================================================================ OOXML packaging

def opc_part(z: zipfile.ZipFile, name: str) -> ET.Element:
    return ET.fromstring(z.read(name))


def opc_rels(z: zipfile.ZipFile, part: str) -> Dict[str, Tuple[str, str, bool]]:
    """rId -> (type, resolved target, external) for the relationships of `part`."""
    folder, base = os.path.split(part)
    rels_name = f"{folder}/_rels/{base}.rels" if folder else f"_rels/{base}.rels"
    if rels_name not in z.namelist():
        return {}
    out = {}
    for r in opc_part(z, rels_name).iter(PR + "Relationship"):
        external = r.get("TargetMode") == "External"
        target = r.get("Target")
        if not external:
            target = os.path.normpath(os.path.join(folder, target)).replace(os.sep, "/").lstrip("/")
        out[r.get("Id")] = (r.get("Type").rsplit("/", 1)[-1], target, external)
    return out


def opc_check(z: zipfile.ZipFile) -> List[str]:
    """Every part has a content type, and every internal relationship target exists."""
    names = set(z.namelist())
    if "[Content_Types].xml" not in names:
        return ["no [Content_Types].xml"]
    types = opc_part(z, "[Content_Types].xml")
    defaults = {d.get("Extension").lower() for d in types.iter(CT + "Default")}
    overrides = {o.get("PartName").lstrip("/") for o in types.iter(CT + "Override")}
    probs = [f"part {n} has no content type" for n in sorted(names - {"[Content_Types].xml"})
             if n not in overrides and n.rsplit(".", 1)[-1].lower() not in defaults]
    probs += [f"content type for missing part {n}" for n in sorted(overrides - names)]
    for n in sorted(names):
        if n.endswith(".rels"):
            src = n.replace("_rels/", "")[:-5]
            for rid, (_typ, target, ext) in opc_rels(z, src).items():
                if not ext and target not in names:
                    probs.append(f"{n} {rid} points at missing {target}")
    return probs


def main_part(z: zipfile.ZipFile) -> str:
    return next(t for typ, t, _e in _root_rels(z).values() if typ == "officeDocument")


def _root_rels(z: zipfile.ZipFile) -> Dict[str, Tuple[str, str, bool]]:
    out = {}
    for r in opc_part(z, "_rels/.rels").iter(PR + "Relationship"):
        out[r.get("Id")] = (r.get("Type").rsplit("/", 1)[-1], r.get("Target").lstrip("/"), False)
    return out


def core_meta(z: zipfile.ZipFile) -> Dict:
    target = next(t for typ, t, _e in _root_rels(z).values() if typ == "core-properties")
    c = opc_part(z, target)

    def get(tag):
        el = c.find(tag)
        return el.text or "" if el is not None else ""
    kw = get(CP + "keywords")
    return {"title": get(DC + "title"), "subject": get(DC + "subject"), "author": get(DC + "creator"),
            "keywords": kw.split("; ") if kw else [], "description": get(DC + "description"),
            "language": get(DC + "language"), "created": get(DCT + "created"), "modified": get(DCT + "modified")}


# ================================================================ DOCX reader

class DocxReader:
    def __init__(self, z: zipfile.ZipFile):
        self.z = z
        self.main = main_part(z)
        self.rels = opc_rels(z, self.main)
        self.styles: Dict[str, str] = {}
        self.numfmt: Dict[Tuple[str, str], str] = {}
        for typ, target, _e in self.rels.values():
            if typ == "styles":
                for s in opc_part(z, target).iter(W + "style"):
                    name = s.find(W + "name")
                    self.styles[s.get(W + "styleId")] = (name.get(W + "val") if name is not None else "").lower()
            if typ == "numbering":
                num = opc_part(z, target)
                abstract = {a.get(W + "abstractNumId"): a for a in num.iter(W + "abstractNum")}
                for n in num.iter(W + "num"):
                    a = abstract[n.find(W + "abstractNumId").get(W + "val")]
                    for lvl in a.iter(W + "lvl"):
                        self.numfmt[(n.get(W + "numId"), lvl.get(W + "ilvl"))] = lvl.find(W + "numFmt").get(W + "val")
        self.footnote_ids: List[str] = []
        self.comments_anchor: Dict[str, str] = {}
        self.links: List[Dict] = []
        self.deleted: List[Dict] = []
        self.inserted: List[Dict] = []

    def paragraph(self, p: ET.Element) -> Tuple[str, List[List], bool]:
        runs: List[List] = []
        state = {"brk": False}
        active: List[str] = []

        def add(text: str, b: bool, i: bool) -> None:
            if not text:
                return
            for cid in active:
                self.comments_anchor[cid] = self.comments_anchor.get(cid, "") + text
            if runs and runs[-1][1] == b and runs[-1][2] == i:
                runs[-1][0] += text
            else:
                runs.append([text, b, i])

        def walk(el: ET.Element, ctx: Dict) -> None:
            for ch in el:
                tag = ch.tag
                if tag == W + "r":
                    rpr = ch.find(W + "rPr")
                    b = on(rpr.find(W + "b")) if rpr is not None else False
                    i = on(rpr.find(W + "i")) if rpr is not None else False
                    text = ""
                    for x in ch:
                        if x.tag == W + "t":
                            text += x.text or ""
                        elif x.tag == W + "delText":
                            text += x.text or ""
                        elif x.tag == W + "tab":
                            text += "\t"
                        elif x.tag in (W + "br", W + "cr"):
                            if x.get(W + "type") == "page":
                                state["brk"] = True
                            else:
                                text += "\n"
                        elif x.tag == W + "footnoteReference":
                            self.footnote_ids.append(x.get(W + "id"))
                    if "del" in ctx:
                        if text:
                            self.deleted.append({"author": ctx["del"], "text": text})
                        continue
                    if "ins" in ctx and text:
                        self.inserted.append({"author": ctx["ins"], "text": text})
                    if "link" in ctx and text:
                        if self.links and self.links[-1].get("_el") is ctx["link_el"]:
                            self.links[-1]["text"] += text
                        else:
                            self.links.append({"text": text, "url": ctx["link"], "_el": ctx["link_el"]})
                    add(text, b, i)
                elif tag == W + "hyperlink":
                    target = self.rels.get(ch.get(R_ID), ("", "", True))[1]
                    walk(ch, {**ctx, "link": target, "link_el": ch})
                elif tag == W + "ins":
                    walk(ch, {**ctx, "ins": ch.get(W + "author")})
                elif tag == W + "del":
                    walk(ch, {**ctx, "del": ch.get(W + "author")})
                elif tag == W + "commentRangeStart":
                    active.append(ch.get(W + "id"))
                elif tag == W + "commentRangeEnd":
                    if ch.get(W + "id") in active:
                        active.remove(ch.get(W + "id"))
                elif tag in (W + "smartTag", W + "fldSimple", W + "sdt", W + "sdtContent"):
                    walk(ch, ctx)

        walk(p, {})
        return "".join(r[0] for r in runs), runs, state["brk"]

    def cell_text(self, tc: ET.Element) -> str:
        return "\n\n".join(self.paragraph(p)[0] for p in tc.findall(W + "p"))

    def table(self, tbl: ET.Element) -> Dict:
        grid: List[List[Optional[str]]] = []
        spans: Dict[Tuple[int, int], List[int]] = {}
        for r, tr in enumerate(tbl.findall(W + "tr")):
            row: List[Optional[str]] = []
            for tc in tr.findall(W + "tc"):
                pr = tc.find(W + "tcPr")
                span = int(pr.find(W + "gridSpan").get(W + "val")) if pr is not None and pr.find(W + "gridSpan") is not None else 1
                vm = pr.find(W + "vMerge") if pr is not None else None
                c = len(row)
                if vm is not None and vm.get(W + "val", "continue") == "continue":
                    up = next(rr for rr in range(r - 1, -1, -1) if grid[rr][c] is not None)
                    spans[(up, c)][0] += 1
                    row += [None] * span
                    continue
                row.append(self.cell_text(tc))
                row += [None] * (span - 1)
                spans[(r, c)] = [1, span]
            grid.append(row)
        merges = sorted([r, c, rs, cs] for (r, c), (rs, cs) in spans.items() if rs > 1 or cs > 1)
        return {"kind": "table", "rows": grid, "merges": merges}

    def read(self) -> Dict:
        doc = opc_part(self.z, self.main)
        body = doc.find(W + "body")
        blocks = []
        header = footer = None
        for el in body:
            if el.tag == W + "p":
                text, runs, brk = self.paragraph(el)
                ppr = el.find(W + "pPr")
                style = ""
                numpr = None
                if ppr is not None:
                    ps = ppr.find(W + "pStyle")
                    style = self.styles.get(ps.get(W + "val"), "") if ps is not None else ""
                    numpr = ppr.find(W + "numPr")
                if brk and not text:
                    blocks.append({"kind": "page_break"})
                    continue
                if not text:
                    continue  # empty paragraphs are layout, not content
                m = re.fullmatch(r"heading (\d)", style)
                if m:
                    blocks.append({"kind": "heading", "level": int(m.group(1)), "text": text, "runs": runs})
                elif numpr is not None:
                    num = numpr.find(W + "numId").get(W + "val")
                    lvl = numpr.find(W + "ilvl").get(W + "val")
                    kind = "bullet" if self.numfmt.get((num, lvl)) == "bullet" else "number"
                    blocks.append({"kind": "list_item", "list": kind, "level": int(lvl), "text": text, "runs": runs})
                else:
                    blocks.append({"kind": "paragraph", "text": text, "runs": runs})
            elif el.tag == W + "tbl":
                blocks.append(self.table(el))
            elif el.tag == W + "sectPr":
                for ref in el:
                    if ref.tag in (W + "headerReference", W + "footerReference"):
                        part = self.rels[ref.get(R_ID)][1]
                        text = "\n".join(self.paragraph(p)[0] for p in opc_part(self.z, part).iter(W + "p"))
                        if ref.tag == W + "headerReference":
                            header = text
                        else:
                            footer = text
        notes, comments = {}, {}
        for typ, target, _e in self.rels.values():
            if typ == "footnotes":
                for fn in opc_part(self.z, target).iter(W + "footnote"):
                    notes[fn.get(W + "id")] = "\n".join(self.paragraph(p)[0] for p in fn.iter(W + "p")).strip()
            if typ == "comments":
                for c in opc_part(self.z, target).iter(W + "comment"):
                    comments[c.get(W + "id")] = {"author": c.get(W + "author"), "date": c.get(W + "date"),
                                                 "text": "\n".join(self.paragraph(p)[0] for p in c.iter(W + "p"))}
        return {"meta": core_meta(self.z), "header": header, "footer": footer, "blocks": blocks,
                "footnotes": [notes[i] for i in self.footnote_ids],
                "comments": [{**comments[cid], "anchor": text} for cid, text in sorted(self.comments_anchor.items())],
                "links": [{"text": l["text"], "url": l["url"]} for l in self.links],
                "deleted": self.deleted, "inserted": self.inserted}


# ================================================================ ODF reader (text and spreadsheet)

def odf_check(z: zipfile.ZipFile, mime: str) -> List[str]:
    probs = []
    first = z.infolist()[0]
    if first.filename != "mimetype":
        probs.append("first entry is not mimetype")
    elif first.compress_type != zipfile.ZIP_STORED or first.extra:
        probs.append("mimetype is compressed or has an extra field")
    elif z.read("mimetype").decode("ascii") != mime:
        probs.append(f"mimetype is {z.read('mimetype')!r}")
    listed = {e.get(MF + "full-path") for e in ET.fromstring(z.read("META-INF/manifest.xml")).iter(MF + "file-entry")}
    probs += [f"{n} not in META-INF/manifest.xml" for n in z.namelist()
              if n not in listed and n not in ("mimetype", "META-INF/manifest.xml")]
    return probs


def odf_meta(z: zipfile.ZipFile) -> Dict:
    m = ET.fromstring(z.read("meta.xml")).find(O + "meta")

    def get(tag):
        el = m.find(tag)
        return el.text or "" if el is not None else ""
    return {"title": get(DC + "title"), "subject": get(DC + "subject"), "author": get(META + "initial-creator"),
            "keywords": [k.text for k in m.findall(META + "keyword")], "description": get(DC + "description"),
            "language": get(DC + "language"), "created": get(META + "creation-date"), "modified": get(DC + "date")}


class OdfText:
    """ODF paragraph text with the white-space rules of ODF 1.3 part 3, 6.1.2: runs of
    literal white space collapse to one space and are dropped at the start of a paragraph;
    text:s, text:tab and text:line-break are kept."""

    def __init__(self, styles: Dict[str, Tuple[bool, bool]]):
        self.styles = styles
        self.runs: List[List] = []
        self.collapsible = True  # True at paragraph start and after literal white space
        self.hooks: List = []

    def add(self, text: str, fmt: Tuple[bool, bool], literal: bool) -> None:
        out = ""
        for ch in text:
            if literal and ch in " \t\n\r":
                if self.collapsible:
                    continue
                out += " "
                self.collapsible = True
            else:
                out += ch
                self.collapsible = False
        if not out:
            return
        for h in self.hooks:
            h(out)
        if self.runs and self.runs[-1][1:] == list(fmt):
            self.runs[-1][0] += out
        else:
            self.runs.append([out, *fmt])

    def text(self) -> str:
        if self.runs and self.collapsible and self.runs[-1][0].endswith(" "):
            self.runs[-1][0] = self.runs[-1][0][:-1]  # trailing collapsible space
        return "".join(r[0] for r in self.runs)


class OdtReader:
    def __init__(self, z: zipfile.ZipFile):
        self.z = z
        self.content = ET.fromstring(z.read("content.xml"))
        self.styles_doc = ET.fromstring(z.read("styles.xml"))
        self.text_styles: Dict[str, Tuple[bool, bool]] = {}
        self.breaks: set = set()
        self.list_kind: Dict[str, str] = {}
        for root in (self.styles_doc, self.content):
            for st in root.iter(S + "style"):
                tp = st.find(S + "text-properties")
                if tp is not None:
                    self.text_styles[st.get(S + "name")] = (tp.get(FO + "font-weight") == "bold",
                                                            tp.get(FO + "font-style") == "italic")
                pp = st.find(S + "paragraph-properties")
                if pp is not None and pp.get(FO + "break-before") == "page":
                    self.breaks.add(st.get(S + "name"))
            for ls in root.iter(TX + "list-style"):
                first = ls[0]
                self.list_kind[ls.get(S + "name")] = "bullet" if first.tag == TX + "list-level-style-bullet" else "number"
        self.changes: Dict[str, Tuple[str, str, str]] = {}
        for region in self.content.iter(TX + "changed-region"):
            kind = region[0]
            author = kind.find(O + "change-info").find(DC + "creator").text
            deleted = "\n".join(self.inline(p).text() for p in kind.findall(TX + "p"))
            self.changes[region.get(TX + "id")] = (kind.tag.split("}")[1], author, deleted)
        self.footnotes: List[str] = []
        self.comments: List[Dict] = []
        self.links: List[Dict] = []
        self.deleted: List[Dict] = []
        self.inserted: List[Dict] = []

    def inline(self, p: ET.Element, record: bool = False) -> OdfText:
        acc = OdfText(self.text_styles)
        open_comments: Dict[str, Dict] = {}
        open_ins: Dict[str, Dict] = {}

        def walk(el: ET.Element, fmt: Tuple[bool, bool]) -> None:
            if el.text:
                acc.add(el.text, fmt, True)
            for ch in el:
                tag = ch.tag
                if tag == TX + "s":
                    acc.add(" " * int(ch.get(TX + "c", "1")), fmt, False)
                elif tag == TX + "tab":
                    acc.add("\t", fmt, False)
                elif tag == TX + "line-break":
                    acc.add("\n", fmt, False)
                elif tag == TX + "span":
                    walk(ch, self.text_styles.get(ch.get(TX + "style-name"), fmt))
                elif tag == TX + "a":
                    before = "".join(r[0] for r in acc.runs)
                    walk(ch, fmt)
                    if record:
                        self.links.append({"text": "".join(r[0] for r in acc.runs)[len(before):], "url": ch.get(XL + "href")})
                elif tag == TX + "note":
                    if record:
                        body = ch.find(TX + "note-body")
                        self.footnotes.append("\n".join(self.inline(q).text() for q in body.findall(TX + "p")))
                elif tag == O + "annotation":
                    c = {"author": ch.find(DC + "creator").text, "date": ch.find(DC + "date").text,
                         "text": "\n".join(self.inline(q).text() for q in ch.findall(TX + "p")), "anchor": ""}
                    name = ch.get(O + "name")
                    open_comments[name] = c
                    acc.hooks.append(c_hook(c))
                    if record:
                        self.comments.append(c)
                elif tag == O + "annotation-end":
                    c = open_comments.pop(ch.get(O + "name"), None)
                    acc.hooks = [h for h in acc.hooks if getattr(h, "target", None) is not c]
                elif tag == TX + "change-start":
                    _k, author, _d = self.changes[ch.get(TX + "change-id")]
                    e = {"author": author, "text": ""}
                    open_ins[ch.get(TX + "change-id")] = e
                    acc.hooks.append(c_hook(e, "text"))
                    if record:
                        self.inserted.append(e)
                elif tag == TX + "change-end":
                    e = open_ins.pop(ch.get(TX + "change-id"), None)
                    acc.hooks = [h for h in acc.hooks if getattr(h, "target", None) is not e]
                elif tag == TX + "change":
                    _k, author, deleted = self.changes[ch.get(TX + "change-id")]
                    if record:
                        self.deleted.append({"author": author, "text": deleted})
                elif tag in (TX + "soft-page-break", TX + "bookmark", TX + "bookmark-start", TX + "bookmark-end"):
                    pass
                else:
                    walk(ch, fmt)
                if ch.tail:
                    acc.add(ch.tail, fmt, True)

        walk(p, (False, False))
        return acc

    def para_block(self, p: ET.Element, kind: str, **extra) -> Dict:
        acc = self.inline(p, record=True)
        text = acc.text()
        return {"kind": kind, **extra, "text": text, "runs": acc.runs}

    def list_items(self, lst: ET.Element, level: int, kind: str, out: List[Dict]) -> None:
        kind = self.list_kind.get(lst.get(TX + "style-name"), kind)
        for item in lst.findall(TX + "list-item"):
            for ch in item:
                if ch.tag in (TX + "p", TX + "h"):
                    out.append(self.para_block(ch, "list_item", list=kind, level=level))
                elif ch.tag == TX + "list":
                    self.list_items(ch, level + 1, kind, out)

    def table(self, tbl: ET.Element) -> Dict:
        grid, merges = [], []
        rows = [r for r in tbl.iter(TB + "table-row")]
        for r, tr in enumerate(rows):
            row: List[Optional[str]] = []
            for cell in tr:
                n = int(cell.get(TB + "number-columns-repeated", "1"))
                if cell.tag == TB + "covered-table-cell":
                    row += [None] * n
                    continue
                for _ in range(n):
                    rs = int(cell.get(TB + "number-rows-spanned", "1"))
                    cs = int(cell.get(TB + "number-columns-spanned", "1"))
                    if rs > 1 or cs > 1:
                        merges.append([r, len(row), rs, cs])
                    row.append("\n\n".join(self.inline(p).text() for p in cell.findall(TX + "p")))
            grid.append(row)
        return {"kind": "table", "rows": grid, "merges": sorted(merges)}

    def read(self) -> Dict:
        body = self.content.find(O + "body").find(O + "text")
        blocks: List[Dict] = []
        for el in body:
            if el.get(TX + "style-name") in self.breaks:
                blocks.append({"kind": "page_break"})
            if el.tag == TX + "h":
                blocks.append(self.para_block(el, "heading", level=int(el.get(TX + "outline-level", "1"))))
            elif el.tag == TX + "p":
                b = self.para_block(el, "paragraph")
                if b["text"]:
                    blocks.append(b)
            elif el.tag == TX + "list":
                self.list_items(el, 0, "bullet", blocks)
            elif el.tag == TB + "table":
                blocks.append(self.table(el))
        hf = {}
        for mp in self.styles_doc.iter(S + "master-page"):
            for kind in ("header", "footer"):
                el = mp.find(S + kind)
                if el is not None:
                    hf[kind] = "\n".join(self.inline(p).text() for p in el.findall(TX + "p"))
        return {"meta": odf_meta(self.z), "header": hf.get("header"), "footer": hf.get("footer"), "blocks": blocks,
                "footnotes": self.footnotes, "comments": self.comments, "links": self.links,
                "deleted": self.deleted, "inserted": self.inserted}


def c_hook(target: Dict, key: str = "anchor"):
    def hook(text: str) -> None:
        target[key] += text
    hook.target = target
    return hook


# ================================================================ document comparison

def expected_doc(m: Dict) -> Dict:
    return {k: m[k] for k in ("header", "footer", "blocks", "footnotes", "comments", "links", "deleted", "inserted")}


def compare_doc(got: Dict, m: Dict, fmt: str) -> List[str]:
    probs = []
    for k, v in m["meta"].items():
        probs += diff(f"meta.{k}", got["meta"].get(k), v)
    want = expected_doc(m)
    for k in ("header", "footer", "footnotes", "links", "deleted", "inserted"):
        probs += diff(k, got[k], want[k])
    probs += diff("comments", [{k: c[k] for k in ("author", "text", "anchor")} for c in got["comments"]],
                  [{k: c[k] for k in ("author", "text", "anchor")} for c in want["comments"]])
    gb, wb_ = got["blocks"], want["blocks"]
    if len(gb) != len(wb_):
        probs.append(f"{len(gb)} blocks, expected {len(wb_)}: {[b.get('text', b['kind'])[:20] for b in gb]}")
    for n, (g, w) in enumerate(zip(gb, wb_)):
        for k in w:
            probs += diff(f"block {n} {k}", g.get(k), w[k])
    return probs


# ================================================================ PDF reader

class PdfName(str):
    pass


class PdfRef(tuple):
    pass


class PdfOp(str):
    pass


class PdfStream:
    def __init__(self, d: Dict, raw: bytes):
        self.d, self.raw = d, raw


WS = b"\x00\t\n\x0c\r "
DELIM = b"()<>[]{}/%"


class PdfLexer:
    def __init__(self, data: bytes, pos: int = 0, resolve=None):
        self.data, self.pos, self.resolve = data, pos, resolve

    def skip(self) -> None:
        d = self.data
        while self.pos < len(d):
            c = d[self.pos]
            if c in WS:
                self.pos += 1
            elif c == 0x25:  # %
                while self.pos < len(d) and d[self.pos] not in b"\r\n":
                    self.pos += 1
            else:
                break

    def token(self):
        self.skip()
        d, p = self.data, self.pos
        if p >= len(d):
            return None
        c = d[p:p + 1]
        if c == b"(":
            return self.literal()
        if d[p:p + 2] == b"<<":
            self.pos += 2
            return "<<"
        if d[p:p + 2] == b">>":
            self.pos += 2
            return ">>"
        if c == b"<":
            end = d.index(b">", p)
            self.pos = end + 1
            h = re.sub(rb"\s", b"", d[p + 1:end])
            return bytes.fromhex((h + b"0" * (len(h) % 2)).decode())
        if c in (b"[", b"]", b"{", b"}"):
            self.pos += 1
            return c.decode()
        if c == b"/":
            q = p + 1
            while q < len(d) and d[q] not in WS and d[q] not in DELIM:
                q += 1
            self.pos = q
            return PdfName(re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m.group(1), 16)]), d[p + 1:q]).decode("latin-1"))
        q = p
        while q < len(d) and d[q] not in WS and d[q] not in DELIM:
            q += 1
        self.pos = q
        word = d[p:q].decode("latin-1")
        if re.fullmatch(r"[+-]?\d+", word):
            return int(word)
        if re.fullmatch(r"[+-]?(\d+\.\d*|\.\d+)", word):
            return float(word)
        return PdfOp(word)

    def literal(self) -> bytes:
        d = self.data
        p = self.pos + 1
        depth, out = 1, bytearray()
        esc = {ord("n"): b"\n", ord("r"): b"\r", ord("t"): b"\t", ord("b"): b"\b", ord("f"): b"\f",
               ord("("): b"(", ord(")"): b")", ord("\\"): b"\\"}
        while True:
            c = d[p]
            if c == 0x5C:
                n = d[p + 1]
                if n in esc:
                    out += esc[n]
                    p += 2
                elif 0x30 <= n <= 0x37:
                    m = re.match(rb"[0-7]{1,3}", d[p + 1:p + 4])
                    out.append(int(m.group(0), 8) & 0xFF)
                    p += 1 + len(m.group(0))
                elif n in b"\r\n":
                    p += 3 if d[p + 1:p + 3] == b"\r\n" else 2
                else:
                    out.append(n)
                    p += 2
                continue
            if c == 0x28:
                depth += 1
            elif c == 0x29:
                depth -= 1
                if depth == 0:
                    self.pos = p + 1
                    return bytes(out)
            out.append(c)
            p += 1

    def obj(self, tok=None):
        tok = self.token() if tok is None else tok
        if tok == "[":
            arr = []
            while True:
                t = self.token()
                if t == "]":
                    return arr
                arr.append(self.obj(t))
        if tok == "<<":
            d = {}
            while True:
                k = self.token()
                if k == ">>":
                    break
                d[k] = self.obj()
            save = self.pos
            if self.token() == "stream":
                p = self.pos
                p += 2 if self.data[p:p + 2] == b"\r\n" else 1
                length = d["Length"]
                if isinstance(length, PdfRef):
                    length = self.resolve(length)
                raw = self.data[p:p + length]
                self.pos = p + length
                if self.token() != "endstream":
                    raise ValueError("stream Length does not end at endstream")
                return PdfStream(d, raw)
            self.pos = save
            return d
        if isinstance(tok, int):
            save = self.pos
            t2 = self.token()
            if isinstance(t2, int):
                t3 = self.token()
                if t3 == "R":
                    return PdfRef((tok, t2))
            self.pos = save
            return tok
        if tok == "true":
            return True
        if tok == "false":
            return False
        if tok == "null":
            return None
        return tok


class PdfFile:
    def __init__(self, data: bytes):
        self.data = data
        self.xref: Dict[int, Tuple] = {}
        self.cache: Dict[int, object] = {}
        self.trailer: Dict = {}
        self.problems: List[str] = []
        start = int(re.findall(rb"startxref\s+(\d+)", data)[-1])
        first = True
        while start is not None:
            trailer = self.read_xref(start)
            if first:
                self.trailer = trailer
                first = False
            start = trailer.get("Prev")
        for n, e in self.xref.items():  # structural: every offset lands on "n g obj"
            if e[0] == 1 and not re.match(rb"%d\s+%d\s+obj" % (n, e[2]), data[e[1]:e[1] + 20]):
                self.problems.append(f"xref offset for object {n} does not point at its header")

    def read_xref(self, pos: int) -> Dict:
        lex = PdfLexer(self.data, pos, self.resolve)
        tok = lex.token()
        if tok == "xref":
            while True:
                t = lex.token()
                if t == "trailer":
                    return lex.obj()
                start, count = t, lex.token()
                for n in range(start, start + count):
                    off, gen, kind = lex.token(), lex.token(), lex.token()
                    if kind == "n":
                        self.xref.setdefault(n, (1, off, gen))
                    else:
                        self.xref.setdefault(n, (0,))
        _gen, _obj = lex.token(), lex.token()
        st = lex.obj()
        d = st.d
        data = self.decode(st)
        w = d["W"]
        index = d.get("Index", [0, d["Size"]])
        rec = sum(w)
        k = 0
        for s, cnt in zip(index[::2], index[1::2]):
            for n in range(s, s + cnt):
                row = data[k:k + rec]
                k += rec
                f = [int.from_bytes(row[sum(w[:j]):sum(w[:j + 1])], "big") if w[j] else (1 if j == 0 else 0) for j in range(3)]
                if f[0] == 1:
                    self.xref.setdefault(n, (1, f[1], f[2]))
                elif f[0] == 2:
                    self.xref.setdefault(n, (2, f[1], f[2]))
                else:
                    self.xref.setdefault(n, (0,))
        return d

    def decode(self, st: PdfStream) -> bytes:
        filters = st.d.get("Filter")
        filters = filters if isinstance(filters, list) else ([filters] if filters else [])
        data = st.raw
        for f in filters:
            if f == "FlateDecode":
                data = zlib.decompress(data)
            else:
                raise ValueError(f"unsupported filter {f}")
        return data

    def resolve(self, o):
        while isinstance(o, PdfRef):
            o = self.get(o[0])
        return o

    def get(self, n: int):
        if n in self.cache:
            return self.cache[n]
        e = self.xref.get(n, (0,))
        if e[0] == 1:
            lex = PdfLexer(self.data, e[1], self.resolve)
            lex.token(), lex.token(), lex.token()
            o = lex.obj()
        elif e[0] == 2:
            st = self.resolve(PdfRef((e[1], 0)))
            data = self.decode(st)
            first = st.d["First"]
            lex = PdfLexer(data[:first])
            pairs = [(lex.token(), lex.token()) for _ in range(st.d["N"])]
            o = PdfLexer(data, first + pairs[e[2]][1], self.resolve).obj()
        else:
            o = None
        self.cache[n] = o
        return o

    def pages(self) -> List[Dict]:
        out = []

        def walk(node, inherited):
            node = self.resolve(node)
            inh = dict(inherited)
            for k in ("Resources", "MediaBox", "Rotate"):
                if k in node:
                    inh[k] = self.resolve(node[k])
            if node.get("Type") == "Pages":
                for kid in self.resolve(node["Kids"]):
                    walk(kid, inh)
            else:
                out.append({"node": node, **inh})
        walk(self.resolve(self.trailer["Root"])["Pages"], {})
        return out


def pdf_text_string(b) -> str:
    if isinstance(b, bytes) and b.startswith(b"\xfe\xff"):
        return b[2:].decode("utf-16-be")
    return b.decode("latin-1") if isinstance(b, bytes) else str(b)


def font_decoder(pdf: PdfFile, font: Dict):
    tu = font.get("ToUnicode")
    if tu is not None:
        cmap = pdf.decode(pdf.resolve(tu)).decode("latin-1")
        table: Dict[bytes, str] = {}
        for block in re.findall(r"beginbfchar(.*?)endbfchar", cmap, re.S):
            for src, dst in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
                table[bytes.fromhex(src)] = bytes.fromhex(dst).decode("utf-16-be")
        for block in re.findall(r"beginbfrange(.*?)endbfrange", cmap, re.S):
            for lo, hi, dst in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
                base = bytes.fromhex(dst).decode("utf-16-be")
                for k, code in enumerate(range(int(lo, 16), int(hi, 16) + 1)):
                    table[code.to_bytes(len(lo) // 2, "big")] = base[:-1] + chr(ord(base[-1]) + k)
        width = len(next(iter(table))) if table else 1
        return lambda b: "".join(table.get(b[k:k + width], "�") for k in range(0, len(b), width))
    if font.get("Encoding") == "WinAnsiEncoding":
        return lambda b: b.decode("cp1252", "replace")
    return lambda b: b.decode("latin-1")


def page_lines(pdf: PdfFile, page: Dict) -> List[str]:
    node = page["node"]
    contents = pdf.resolve(node.get("Contents"))
    if contents is None:
        return []
    streams = contents if isinstance(contents, list) else [contents]
    data = b"\n".join(pdf.decode(pdf.resolve(s)) for s in streams)
    fonts = pdf.resolve((page.get("Resources") or {}).get("Font", {})) or {}
    decoders = {name: font_decoder(pdf, pdf.resolve(f)) for name, f in fonts.items()}
    lex = PdfLexer(data)
    operands, lines, line, dec = [], [], "", None
    while True:
        tok = lex.token()
        if tok is None:
            break
        if isinstance(tok, PdfOp) and tok not in ("true", "false", "null"):
            op = str(tok)
            if op in ("Td", "TD", "Tm", "T*", "'", '"', "ET") and line:
                lines.append(line)
                line = ""
            if op == "Tf":
                dec = decoders[operands[0]]
            elif op in ("Tj", "'", '"'):
                line += dec(operands[-1])
            elif op == "TJ":
                line += "".join(dec(x) for x in operands[0] if isinstance(x, bytes))
            operands = []
        else:
            operands.append(lex.obj(tok))
    return lines


def read_pdf(data: bytes) -> Tuple[Dict, List[str]]:
    pdf = PdfFile(data)
    info = pdf.resolve(pdf.trailer.get("Info")) or {}
    root = pdf.resolve(pdf.trailer["Root"])
    pages = pdf.pages()
    got = {"pages": [page_lines(pdf, p) for p in pages], "page_count": len(pages),
           "mediaboxes": [[int(v) if float(v).is_integer() else v for v in p["MediaBox"]] for p in pages],
           "rotate": [p.get("Rotate", 0) for p in pages],
           "title": pdf_text_string(info.get("Title", b"")), "author": pdf_text_string(info.get("Author", b"")),
           "subject": pdf_text_string(info.get("Subject", b"")), "keywords": pdf_text_string(info.get("Keywords", b"")),
           "lang": pdf_text_string(root.get("Lang", b"")), "links": [], "comments": [],
           "type3_text": False}
    for n, p in enumerate(pages, 1):
        for an in pdf.resolve(p["node"].get("Annots", [])) or []:
            an = pdf.resolve(an)
            if an.get("Subtype") == "Link":
                got["links"].append({"page": n, "url": pdf_text_string(pdf.resolve(an["A"])["URI"])})
            elif an.get("Subtype") == "Text":
                got["comments"].append({"page": n, "author": pdf_text_string(an.get("T", b"")),
                                        "text": pdf_text_string(an.get("Contents", b""))})
        fonts = pdf.resolve((p.get("Resources") or {}).get("Font", {})) or {}
        if any(pdf.resolve(f).get("Subtype") == "Type3" for f in fonts.values()):
            got["type3_text"] = True
    return got, pdf.problems


def compare_pdf(got: Dict, want: Dict) -> List[str]:
    probs = []
    for k in want:
        if k == "pages":
            for n, (g, w) in enumerate(zip(got["pages"], want["pages"]), 1):
                probs += diff(f"page {n} text", g, w)
            continue
        probs += diff(k, got[k], want[k])
    return probs


# ================================================================ XLSX reader

BUILTIN_FMT = {**{i: "date" for i in (14, 15, 16, 17)}, **{i: "time" for i in (18, 19, 20, 21, 45, 46, 47)},
               22: "datetime", 9: "percent", 10: "percent", 2: "decimal2", 4: "decimal2"}


def classify_code(code: str) -> Optional[str]:
    plain = re.sub(r'"[^"]*"|\\.', "", code).lower()
    if "%" in plain:
        return "percent"
    if "$" in code or "[$" in code:
        return "currency"
    has_date = bool(re.search(r"[yd]", plain))
    has_time = bool(re.search(r"[hs]", plain))
    if has_date and has_time:
        return "datetime"
    if has_date:
        return "date"
    if has_time:
        return "time"
    if re.fullmatch(r"#?,?#*0\.00", plain):
        return "decimal2"
    return None


def from_serial(v: float, kind: str, date1904: bool) -> str:
    days = int(v // 1)
    secs = round((v - days) * 86400)
    if kind == "time":
        return f"{secs // 3600:02d}:{secs % 3600 // 60:02d}:{secs % 60:02d}"
    if date1904:
        base = dt.datetime(1904, 1, 1)
    elif days < 60:
        base = dt.datetime(1899, 12, 31)
    elif days == 60:
        raise ValueError("serial 60 is Excel's non-existent 1900-02-29")
    else:
        base = dt.datetime(1899, 12, 30)
    stamp = base + dt.timedelta(days=days, seconds=secs)
    return stamp.date().isoformat() if kind == "date" else stamp.isoformat()


def xlsx_rich(si: ET.Element) -> Tuple[str, Optional[List[List]]]:
    runs = si.findall(X + "r")
    if not runs:
        t = si.find(X + "t")
        return (t.text or "" if t is not None else ""), None
    rich = []
    for r in runs:
        rpr = r.find(X + "rPr")
        rich.append([r.find(X + "t").text or "", on(rpr.find(X + "b") if rpr is not None else None, "val"),
                     on(rpr.find(X + "i") if rpr is not None else None, "val")])
    return "".join(x[0] for x in rich), rich


def read_xlsx(z: zipfile.ZipFile) -> Dict:
    wb_part = main_part(z)
    rels = opc_rels(z, wb_part)
    book = opc_part(z, wb_part)
    pr = book.find(X + "workbookPr")
    date1904 = pr is not None and pr.get("date1904") in ("1", "true")
    shared: List[Tuple[str, Optional[List]]] = []
    fmt_of_xf: List[Optional[str]] = []
    for typ, target, _e in rels.values():
        if typ == "sharedStrings":
            shared = [xlsx_rich(si) for si in opc_part(z, target).findall(X + "si")]
        if typ == "styles":
            st = opc_part(z, target)
            custom = {int(n.get("numFmtId")): n.get("formatCode") for n in st.iter(X + "numFmt")}
            for xf in st.find(X + "cellXfs").findall(X + "xf"):
                fid = int(xf.get("numFmtId", "0"))
                fmt_of_xf.append(classify_code(custom[fid]) if fid in custom else BUILTIN_FMT.get(fid))
    sheets = []
    for s in book.find(X + "sheets").findall(X + "sheet"):
        part = rels[s.get(R_ID)][1]
        ws = opc_part(z, part)
        cells = []
        for c in ws.iter(X + "c"):
            t = c.get("t", "n")
            fmt = fmt_of_xf[int(c.get("s", "0"))]
            f = c.find(X + "f")
            v = c.find(X + "v")
            e = {"ref": c.get("r"), "formula": f.text if f is not None else None}
            if t == "s":
                text, rich = shared[int(v.text)]
                e.update(type="string", value=text, rich=rich, format=None)
            elif t == "inlineStr":
                e.update(type="string", value="".join(x.text or "" for x in c.find(X + "is").iter(X + "t")),
                         inline=True, format=None)
            elif t == "str":
                e.update(type="string", value=v.text or "", format=None)
            elif t == "b":
                e.update(type="bool", value=v.text == "1", format=None)
            elif t == "e":
                e.update(type="error", value=v.text, format=None)
            else:
                num = float(v.text)
                if fmt in ("date", "time", "datetime"):
                    e.update(type=fmt, value=from_serial(num, fmt, date1904), format=fmt, serial=num)
                else:
                    e.update(type="number", value=num, format=fmt)
            cells.append(e)
        mc = ws.find(X + "mergeCells")
        merges = [m.get("ref") for m in mc.findall(X + "mergeCell")] if mc is not None else []
        sheets.append({"name": s.get("name"), "hidden": s.get("state") in ("hidden", "veryHidden"),
                       "cells": cells, "merges": merges})
    return {"date1904": date1904, "sheets": sheets}


# ================================================================ ODS reader

def read_ods(z: zipfile.ZipFile) -> Dict:
    content = ET.fromstring(z.read("content.xml"))
    data_fmt: Dict[str, Optional[str]] = {}
    auto = content.find(O + "automatic-styles")
    for el in auto:
        name = el.get(S + "name")
        if el.tag == NUM + "date-style":
            data_fmt[name] = "datetime" if el.find(NUM + "hours") is not None else "date"
        elif el.tag == NUM + "time-style":
            data_fmt[name] = "time"
        elif el.tag == NUM + "percentage-style":
            data_fmt[name] = "percent"
        elif el.tag == NUM + "currency-style":
            data_fmt[name] = "currency"
        elif el.tag == NUM + "number-style":
            n = el.find(NUM + "number")
            data_fmt[name] = "decimal2" if n is not None and n.get(NUM + "decimal-places") == "2" else None
    cell_fmt = {st.get(S + "name"): data_fmt.get(st.get(S + "data-style-name"))
                for st in auto.iter(S + "style") if st.get(S + "family") == "table-cell"}
    hidden_styles = {st.get(S + "name") for st in auto.iter(S + "style")
                     if st.find(S + "table-properties") is not None
                     and st.find(S + "table-properties").get(TB + "display") == "false"}
    text_styles = {st.get(S + "name"): (st.find(S + "text-properties").get(FO + "font-weight") == "bold",
                                        st.find(S + "text-properties").get(FO + "font-style") == "italic")
                   for st in auto.iter(S + "style") if st.find(S + "text-properties") is not None}
    reader = OdtReader.__new__(OdtReader)
    reader.text_styles = text_styles
    reader.changes = {}
    sheet_el = content.find(O + "body").find(O + "spreadsheet")
    null = sheet_el.find(TB + "calculation-settings")
    date1904 = null is not None and null.find(TB + "null-date").get(TB + "date-value") == "1904-01-01"
    sheets = []
    for tbl in sheet_el.findall(TB + "table"):
        cells, merges = [], []
        r = 0
        for tr in tbl.iter(TB + "table-row"):
            nrep = int(tr.get(TB + "number-rows-repeated", "1"))
            col = 0
            has = False
            for cell in tr:
                n = int(cell.get(TB + "number-columns-repeated", "1"))
                vt = cell.get(O + "value-type")
                if cell.tag == TB + "covered-table-cell" or (vt is None and cell.get(TB + "formula") is None):
                    rs = int(cell.get(TB + "number-rows-spanned", "1"))
                    cs = int(cell.get(TB + "number-columns-spanned", "1"))
                    if rs > 1 or cs > 1:
                        merges.append((r, col, rs, cs))
                    col += n
                    continue
                has = True
                for _ in range(n):
                    rs = int(cell.get(TB + "number-rows-spanned", "1"))
                    cs = int(cell.get(TB + "number-columns-spanned", "1"))
                    if rs > 1 or cs > 1:
                        merges.append((r, col, rs, cs))
                    fmt = cell_fmt.get(cell.get(TB + "style-name"))
                    e = {"ref": f"{col_letters(col + 1)}{r + 1}", "formula": cell.get(TB + "formula")}
                    paras = [reader.inline(p) for p in cell.findall(TX + "p")]
                    if cell.get(CALCEXT + "value-type") == "error":
                        e.update(type="error", value=paras[0].text(), format=None)
                    elif vt == "string":
                        rich = [x for p in paras for x in p.runs]
                        e.update(type="string", value="\n".join(p.text() for p in paras), format=None,
                                 rich=rich if any(x[1] or x[2] for x in rich) else None)
                    elif vt == "boolean":
                        e.update(type="bool", value=cell.get(O + "boolean-value") == "true", format=None)
                    elif vt == "date":
                        v = cell.get(O + "date-value")
                        kind = "datetime" if "T" in v else "date"
                        e.update(type=kind, value=v, format=kind)
                    elif vt == "time":
                        m = re.fullmatch(r"PT(\d+)H(\d+)M(\d+)S", cell.get(O + "time-value"))
                        e.update(type="time", value=f"{int(m.group(1)):02d}:{m.group(2)}:{m.group(3)}", format="time")
                    else:
                        e.update(type="number", value=float(cell.get(O + "value")),
                                 format={"percentage": "percent", "currency": "currency"}.get(vt, fmt))
                    cells.append(e)
                    col += 1
            r += nrep if not has else 1
        sheets.append({"name": tbl.get(TB + "name"), "hidden": tbl.get(TB + "style-name") in hidden_styles,
                       "cells": cells, "merges": [f"{col_letters(c + 1)}{r_ + 1}:{col_letters(c + cs)}{r_ + rs}"
                                                  for r_, c, rs, cs in merges]})
    return {"date1904": date1904, "sheets": sheets}


def col_letters(n: int) -> str:
    s = ""
    while n:
        n, rem = divmod(n - 1, 26)
        s = chr(65 + rem) + s
    return s


def compare_book(got: Dict, m: Dict, fmt: str) -> List[str]:
    probs = []
    if fmt == "xlsx" or m["date1904"]:
        probs += diff("date1904", got["date1904"], m["date1904"])
    probs += diff("sheet names", [s["name"] for s in got["sheets"]], [s["name"] for s in m["sheets"]])
    for gs, ws in zip(got["sheets"], m["sheets"]):
        where = ws["name"]
        probs += diff(f"{where} hidden", gs["hidden"], ws["hidden"])
        probs += diff(f"{where} merges", sorted(gs["merges"]), sorted(ws["merges"]))
        gcells = {c["ref"]: c for c in gs["cells"]}
        probs += diff(f"{where} cells", sorted(gcells), sorted(c["ref"] for c in ws["cells"]))
        for w in ws["cells"]:
            g = gcells.get(w["ref"])
            if g is None:
                continue
            at = f"{where}!{w['ref']}"
            probs += diff(f"{at} type", g["type"], w["type"])
            if w["type"] == "number":
                probs += diff(f"{at} value", float(g["value"]), float(w["value"]))
            else:
                probs += diff(f"{at} value", g["value"], w["value"])
            probs += diff(f"{at} format", g["format"], w["format"])
            want_f = w.get("formula_ods") if fmt == "ods" else w.get("formula")
            probs += diff(f"{at} formula", g["formula"], want_f)
            if "rich" in w or g.get("rich"):
                probs += diff(f"{at} rich", g.get("rich"), w.get("rich"))
            if fmt == "xlsx":
                probs += diff(f"{at} inline", bool(g.get("inline")), bool(w.get("inline")))
                if "serial" in w:
                    probs += diff(f"{at} serial", g["serial"], float(w["serial"]))
    return probs


def compare_csv(rel: str, sheet: Dict) -> List[str]:
    raw = open(path(rel), "rb").read()
    probs = []
    if not raw.startswith(b"\xef\xbb\xbf"):
        probs.append("no UTF-8 BOM")
    body = raw[3:]
    quoted = False
    for k, ch in enumerate(body):  # RFC 4180: records end in CRLF; a bare LF only inside quotes
        if ch == 0x22:
            quoted = not quoted
        elif ch == 0x0A and not quoted and body[k - 1:k] != b"\r":
            probs.append(f"bare LF ending a record at byte {k + 3}")
            break
    rows = list(csv.reader(io.StringIO(body.decode("utf-8"), newline="")))
    want = [[""] * sheet["cols"] for _ in range(sheet["rows"])]
    for c in sheet["cells"]:
        m = re.fullmatch(r"([A-Z]+)(\d+)", c["ref"])
        col = 0
        for ch in m.group(1):
            col = col * 26 + ord(ch) - 64
        want[int(m.group(2)) - 1][col - 1] = c["text"]
    probs += diff("rows", len(rows), len(want))
    for n, (g, w) in enumerate(zip(rows, want), 1):
        probs += diff(f"row {n}", g, w)
    if not body.endswith(b"\r\n") and body:
        probs.append("last record not terminated by CRLF")
    return probs


# ================================================================ main

def report(name: str, count: int, what: str, problems: List[str]) -> bool:
    print(f"{'OK ' if not problems else 'BAD'} {name:16} {count:3} {what}")
    for p in problems[:40]:
        print("    " + p)
    if len(problems) > 40:
        print(f"    ... {len(problems) - 40} more")
    return not problems


def main() -> int:
    ok = True
    docs, books, variants = MAN["documents"], MAN["workbooks"], MAN["pdf_variants"]

    for fmt, reader, check, mime in (("docx", DocxReader, opc_check, None),
                                     ("odt", OdtReader, odf_check, "application/vnd.oasis.opendocument.text")):
        probs = []
        for m in docs:
            with zipfile.ZipFile(path(m["files"][fmt])) as z:
                pk = check(z) if mime is None else check(z, mime)
                probs += [f"{m['id']}: packaging: {p}" for p in pk]
                try:
                    probs += [f"{m['id']}: {p}" for p in compare_doc(reader(z).read(), m, fmt)]
                except Exception as e:  # a reader crash is a finding, not a verifier bug to hide
                    probs.append(f"{m['id']}: could not read ({type(e).__name__}: {e})")
        ok &= report(fmt, len(docs), "documents: metadata, blocks, runs, lists, tables, notes, comments, changes", probs)

    probs = []
    for m in docs:
        got, structural = read_pdf(open(path(m["files"]["pdf"]), "rb").read())
        probs += [f"{m['id']}: {p}" for p in structural + compare_pdf(got, m["pdf"])]
    ok &= report("pdf", len(docs), "documents: page text, Info, links, comments, page boxes, xref offsets", probs)

    probs = []
    for v in variants:
        got, structural = read_pdf(open(path(v["file"]), "rb").read())
        probs += [f"{v['id']}: {p}" for p in structural + compare_pdf(got, v["pdf"])]
    ok &= report("pdf-structure", len(variants), "variants: incremental update, xref/object streams, Flate, rotation, image page", probs)

    for fmt, reader, check, mime in (("xlsx", read_xlsx, opc_check, None),
                                     ("ods", read_ods, odf_check, "application/vnd.oasis.opendocument.spreadsheet")):
        probs = []
        for m in books:
            with zipfile.ZipFile(path(m["files"][fmt])) as z:
                pk = check(z) if mime is None else check(z, mime)
                probs += [f"{m['id']}: packaging: {p}" for p in pk]
                try:
                    probs += [f"{m['id']}: {p}" for p in compare_book(reader(z), m, fmt)]
                except Exception as e:
                    probs.append(f"{m['id']}: could not read ({type(e).__name__}: {e})")
        ok &= report(fmt, len(books), "workbooks: sheets, typed values, formats, formulas, merges, hidden", probs)

    probs, n = [], 0
    for m in books:
        for rel, sheet in zip(m["files"]["csv"], m["sheets"]):
            n += 1
            probs += [f"{rel}: {p}" for p in compare_csv(rel, sheet)]
    ok &= report("csv", n, "sheets: RFC 4180 records, UTF-8 BOM, values as text", probs)

    expected_files = {f for m in docs for f in m["files"].values()} | {v["file"] for v in variants} | \
                     {f for m in books for k, f in m["files"].items() if k != "csv"} | \
                     {f for m in books for f in m["files"]["csv"]}
    on_disk = {os.path.relpath(os.path.join(r, n), F).replace(os.sep, "/") for r, _d, fs in os.walk(F) for n in fs}
    ok &= report("file list", len(on_disk), "files on disk match the manifest",
                 [f"not in manifest: {p}" for p in sorted(on_disk - expected_files)] +
                 [f"missing: {p}" for p in sorted(expected_files - on_disk)])

    print("ALL OK" if ok else "MISMATCHES FOUND")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
