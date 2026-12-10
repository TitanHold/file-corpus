#!/usr/bin/env python3
"""
verify_corpus.py: read every file of the config-edge corpus back and check it against manifest.json.
Prints one OK/BAD line per file, then ALL OK; exits 1 on any mismatch.

Usage:  python3 verify_corpus.py      (Python 3.12+, standard library only)

The readers here are written from the format descriptions and share no code with build_corpus.py:
outline extractors for Markdown/MDX, reStructuredText, AsciiDoc, man(7), DocBook, HTML and RFC
text; an ABNF rule reader; a JSONC comment stripper; a YAML reader covering the constructs these
files use, resolving scalars with both the YAML 1.1 and the YAML 1.2 core schema; readers for .env,
os-release, lsb-release, sysctl.d, Upstart, minijail seccomp policies, ALSA configuration, xorg.conf,
nftables and Cloudflare `_headers`; a unified-diff reader that applies the patch to `before/` and
compares with `after/`; ebuild file-name and variable parsing; checksum lists, the Gentoo Manifest
and the distfile tar are checked against the files they describe; logs are parsed and rendered.
The standard library's json, tomllib, configparser, html.parser, xml.etree, email.header and
tarfile modules are used where they are the reference reader for their format.
"""

from __future__ import annotations

import configparser
import datetime
import email.header
import hashlib
import html.parser
import json
import math
import os
import re
import shlex
import sys
import tarfile
import tomllib
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "formats")


class Bad(Exception):
    pass


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise Bad(msg)


def same(got: Any, want: Any, what: str) -> None:
    if got != want:
        raise Bad(f"{what}: got {json.dumps(got, ensure_ascii=False)[:300]} want "
                  f"{json.dumps(want, ensure_ascii=False)[:300]}")


def raw(rel: str) -> bytes:
    with open(os.path.join(OUT, rel), "rb") as f:
        return f.read()


def decode(data: bytes, strict: bool = True) -> str:
    """Text as a reader that honours BOMs sees it."""
    errors = "strict" if strict else "replace"
    if data.startswith(b"\xff\xfe"):
        return data[2:].decode("utf-16-le", errors)
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors)
    return data.decode("utf-8", errors)


# ================================================================ text properties

def text_props(data: bytes, encoding: str) -> Dict:
    bom = data[:3] == b"\xef\xbb\xbf" or data[:2] == b"\xff\xfe"
    if encoding == "windows-1252":
        text = data.decode("cp1252")
    else:
        text = decode(data, strict=False)
    crlf = len(re.findall("\r\n", text))
    lf = text.count("\n") - crlf
    newline = "none" if not (crlf or lf) else "CRLF" if not lf else "LF" if not crlf else "mixed"
    return {"encoding": encoding, "bom": bom, "newline": newline, "final_newline": text.endswith("\n"),
            "lines": text.count("\n") + (0 if text.endswith("\n") or not text else 1)}


# ================================================================ markup outlines

WS = re.compile(r"[ \t\n\r\f]+")  # ASCII whitespace only: U+00A0 is not collapsed


def strip_inline_md(s: str) -> str:
    s = re.sub(r"`([^`]*)`", r"\1", s)
    s = re.sub(r"(\*{1,3}|_{1,3})(\S(?:.*?\S)?)\1", r"\2", s)
    return s.strip()


def md_outline(text: str, mdx: bool = False) -> Dict:
    lines = text.split("\n")
    out = {"title": None, "headings": [], "code": [], "links": []}
    i = 0
    if lines and lines[0] == "---":
        j = lines.index("---", 1)
        for ln in lines[1:j]:
            m = re.match(r"title:\s*(.+)$", ln)
            if m:
                out["title"] = m.group(1).strip().strip("\"'")
        i = j + 1
    refs = {m.group(1).lower(): m.group(2) for m in re.finditer(r"(?m)^ {0,3}\[([^\]]+)\]:\s*(\S+)", text)}
    para: List[str] = []
    events: List[Tuple[str, Any]] = []  # in document order

    def flush() -> None:
        if para:
            events.append(("text", "\n".join(para)))
            para.clear()

    prev_blank = True
    while i < len(lines):
        ln = lines[i]
        fence = re.match(r"^ {0,3}(`{3,}|~{3,})\s*([^\s`]*)", ln)
        if fence:
            flush()
            mark = fence.group(1)
            body = []
            i += 1
            while i < len(lines) and not re.match(rf"^ {{0,3}}{re.escape(mark[0])}{{{len(mark)},}}\s*$", lines[i]):
                body.append(lines[i])
                i += 1
            out["code"].append([fence.group(2) or None, "\n".join(body)])
            i += 1
            prev_blank = False
            continue
        if prev_blank and ln.startswith("    ") and not para:
            body = []
            while i < len(lines) and (lines[i].startswith("    ") or (lines[i] == "" and i + 1 < len(lines)
                                                                        and lines[i + 1].startswith("    "))):
                body.append(lines[i][4:])
                i += 1
            out["code"].append([None, "\n".join(body)])
            continue
        if re.match(r"^ {0,3}<", ln) or (mdx and re.match(r"^(import|export)\s|^\{", ln)):
            flush()
            while i < len(lines) and lines[i].strip():
                i += 1
            prev_blank = True
            continue
        atx = re.match(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$", ln)
        if atx:
            flush()
            events.append(("h", (len(atx.group(1)), strip_inline_md(atx.group(2) or ""))))
            i += 1
            prev_blank = False
            continue
        if para and len(para) == 1 and re.match(r"^ {0,3}(=+|-+)\s*$", ln):
            events.append(("h", (1 if ln.strip()[0] == "=" else 2, strip_inline_md(para[0]))))
            para.clear()
            i += 1
            continue
        if re.match(r"^ {0,3}\[[^\]]+\]:\s*\S+", ln):
            flush()
            i += 1
            continue
        if not ln.strip():
            flush()
            prev_blank = True
        else:
            para.append(ln)
            prev_blank = False
        i += 1
    flush()
    for kind, v in events:
        if kind == "h":
            out["headings"].append(list(v))
            continue
        t = re.sub(r"`[^`]*`", "", v)
        for m in re.finditer(r"\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)|\[([^\]]*)\]\[([^\]]*)\]|<(https?://[^>]+)>", t):
            if m.group(2):
                out["links"].append(m.group(2))
            elif m.group(5):
                out["links"].append(m.group(5))
            else:
                out["links"].append(refs[(m.group(4) or m.group(3)).lower()])
    return out


def rst_outline(text: str) -> Dict:
    lines = text.split("\n")
    adorn = re.compile(r"^([=\-~^\"'`#*+.:_])\1{2,}\s*$")
    titles: List[Tuple[Tuple[str, bool], str]] = []
    code: List[List] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        if adorn.match(ln) and i + 2 < len(lines) and adorn.match(lines[i + 2]) and lines[i + 1].strip():
            titles.append(((ln[0], True), lines[i + 1].strip()))
            i += 3
            continue
        if ln.strip() and not ln[0].isspace() and i + 1 < len(lines) and adorn.match(lines[i + 1]) \
                and len(lines[i + 1].rstrip()) >= len(ln.rstrip()) and not ln.startswith(".."):
            titles.append(((lines[i + 1][0], False), ln.strip()))
            i += 2
            continue
        m = re.match(r"^\.\. code-block::\s*(\S*)", ln)
        if m or (ln.rstrip().endswith("::") and not ln.startswith("..")):
            lang = m.group(1) if m else None
            i += 1
            while i < len(lines) and (not lines[i].strip() or re.match(r"^\s+:\w", lines[i])):
                i += 1
            ind = len(lines[i]) - len(lines[i].lstrip())
            body = []
            while i < len(lines) and (lines[i].startswith(" " * ind) or not lines[i].strip()):
                body.append(lines[i][ind:])
                i += 1
            while body and not body[-1]:
                body.pop()
            code.append([lang or None, "\n".join(body)])
            continue
        i += 1
    styles: List[Tuple[str, bool]] = []
    for st, _ in titles:
        if st not in styles:
            styles.append(st)
    title = None
    if titles and titles[0][0][1] and sum(1 for st, _ in titles if st == titles[0][0]) == 1:
        title = titles[0][1]
        titles = titles[1:]
        styles.remove(styles[0])
    clean = lambda s: re.sub(r"\*+([^*]+)\*+", r"\1", s)  # noqa: E731
    targets = {m.group(1).lower(): m.group(2) for m in re.finditer(r"(?m)^\.\. _([^:]+):\s*(\S+)", text)}
    links = []
    body = re.sub(r"(?m)^\.\. _[^:]+:.*$", "", text)
    for m in re.finditer(r"`[^`<]*<([^>]+)>`__?|(?<![\w`])(\w+)_(?!\w)", body):
        links.append(m.group(1) if m.group(1) else targets[m.group(2).lower()])
    return {"title": title, "headings": [[styles.index(st) + 1, clean(t)] for st, t in titles], "code": code,
            "links": links}


def adoc_outline(text: str) -> Dict:
    lines = text.split("\n")
    out = {"title": None, "headings": [], "code": [], "links": []}
    i = 0
    attr = None
    while i < len(lines):
        ln = lines[i]
        if ln == "////":
            i = lines.index("////", i + 1) + 1
            continue
        if ln.startswith("//"):
            i += 1
            continue
        m = re.match(r"^\[source,\s*([^\],]+)", ln)
        if m:
            attr = m.group(1)
            i += 1
            continue
        if ln == "----":
            j = lines.index("----", i + 1)
            out["code"].append([attr, "\n".join(lines[i + 1:j])])
            attr = None
            i = j + 1
            continue
        m = re.match(r"^(=+) (\S.*)$", ln)
        if m:
            if len(m.group(1)) == 1:
                out["title"] = m.group(2)
            else:
                out["headings"].append([len(m.group(1)) - 1, m.group(2)])
        elif not ln.startswith("include::") and not ln.startswith(":"):
            for lm in re.finditer(r"(?:link:(\S+?)|(https?://[^\s\[]+))\[", ln):
                out["links"].append(lm.group(1) or lm.group(2))
        i += 1
    return out


def roff_text(s: str) -> str:
    s = re.sub(r"\\f[BIRP]|\\f\(\w\w", "", s)
    return s.replace("\\(em", "\u2014").replace("\\-", "-").replace("\\e", "\\")


def man_outline(text: str) -> Dict:
    out = {"title": None, "headings": [], "code": [], "links": []}
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith('.\\"'):
            i += 1
            continue
        args = shlex.split(ln[3:]) if ln[:1] == "." and len(ln) > 3 else []
        if ln.startswith(".TH "):
            out["title"] = f"{args[0]}({args[1]})"
        elif ln.startswith(".SH ") or ln.startswith(".SS "):
            out["headings"].append([1 if ln[2] == "H" else 2, roff_text(" ".join(args))])
        elif ln == ".nf":
            j = lines.index(".fi", i)
            out["code"].append([None, "\n".join(roff_text(x) for x in lines[i + 1:j])])
            i = j
        elif ln.startswith(".UR "):
            out["links"].append(args[0])
        i += 1
    return out


def docbook_outline(data: bytes) -> Dict:
    ns = {"d": "http://docbook.org/ns/docbook", "x": "http://www.w3.org/1999/xlink"}
    root = ET.fromstring(data)
    d = "{http://docbook.org/ns/docbook}"
    title = f"{root.findtext('d:refmeta/d:refentrytitle', namespaces=ns)}({root.findtext('d:refmeta/d:manvolnum', namespaces=ns)})"
    heads, code, links = [], [], []

    def walk(el: ET.Element, level: int) -> None:
        for ch in el:
            tag = ch.tag
            if tag in (d + "refsect1", d + "refsect2", d + "refsect3", d + "section"):
                lvl = int(tag[-1]) if tag[-1].isdigit() else level + 1
                heads.append([lvl, "".join(ch.find(d + "title").itertext())])
                walk(ch, lvl)
            else:
                if tag == d + "programlisting":
                    code.append([ch.get("language"), "".join(ch.itertext())])
                if tag == d + "link" and ch.get(f"{{{ns['x']}}}href"):
                    links.append(ch.get(f"{{{ns['x']}}}href"))
                walk(ch, level)

    walk(root, 0)
    return {"title": title, "headings": heads, "code": code, "links": links}


class HtmlOutline(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out = {"title": None, "headings": [], "code": [], "links": []}
        self.cap: Optional[List[str]] = None
        self.where: Optional[str] = None
        self.lang: Optional[str] = None
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "title" or re.fullmatch(r"h[1-6]", tag) or (tag == "code" and self.where == "pre"):
            self.where, self.cap = tag, []
            if tag == "code":
                m = re.search(r"language-(\S+)", a.get("class") or "")
                self.lang = m.group(1) if m else None
        elif tag == "pre":
            self.where = "pre"
        if tag == "a" and a.get("href"):
            self.out["links"].append(a["href"])

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip -= 1
        elif self.cap is not None and tag == self.where:
            t = "".join(self.cap)
            if tag == "title":
                self.out["title"] = WS.sub(" ", t).strip()
            elif tag == "code":
                self.out["code"].append([self.lang, t])
            else:
                self.out["headings"].append([int(tag[1]), WS.sub(" ", t).strip()])
            self.cap, self.where = None, None

    def handle_data(self, data):
        if self.cap is not None and not self.skip:
            self.cap.append(data)


def html_outline(data: bytes) -> Tuple[Dict, str]:
    m = re.search(rb"charset=[\"']?([\w-]+)", data[:1024], re.I)
    charset = m.group(1).decode().lower() if m else "utf-8"
    p = HtmlOutline()
    p.feed(data.decode({"windows-1252": "cp1252"}.get(charset, charset)))
    p.close()
    return p.out, charset


def rfc_facts(text: str) -> Dict:
    pages = text.split("\f")
    body = [ln for ln in text.replace("\f", "\n").split("\n")
            if not re.search(r"\[Page \d+\]\s*$", ln) and not re.match(r"^RFC \d+ ", ln)]
    sections = [[m.group(1), m.group(2)] for ln in body for m in [re.match(r"^(\d+(?:\.\d+)*)\.  (\S.*?)\s*$", ln)] if m]
    toc = sum(1 for ln in body if re.match(r"^\s+\d+(?:\.\d+)*\.\s+.*(?: \.){3,}.*\d+\s*$", ln))
    return {"pages": len(pages), "toc_entries": toc, "sections": sections, "joined": WS.sub(" ", " ".join(body))}


CORE = {"ALPHA", "BIT", "CHAR", "CR", "CRLF", "CTL", "DIGIT", "DQUOTE", "HEXDIG", "HTAB", "LF", "LWSP", "OCTET",
        "SP", "VCHAR", "WSP"}


def abnf_facts(data: bytes) -> Dict:
    check(data.count(b"\n") == data.count(b"\r\n"), "ABNF lines must end in CRLF")
    rules: Dict[str, str] = {}
    order, incremental = [], []
    cur = None
    for ln in data.decode("ascii").split("\r\n"):
        ln = re.sub(r';(?=(?:[^"]*"[^"]*")*[^"]*$).*$', "", ln).rstrip()
        if not ln:
            continue
        m = re.match(r"^([A-Za-z][A-Za-z0-9-]*)\s*(=/?)\s*(.*)$", ln)
        if m:
            cur = m.group(1)
            if m.group(2) == "=/":
                incremental.append(cur)
                rules[cur] += " / " + m.group(3)
            else:
                order.append(cur)
                rules[cur] = m.group(3)
        else:
            check(ln[0].isspace() and cur is not None, "a line that is neither a rule nor a continuation")
            rules[cur] += " " + ln.strip()
    used = set()
    for body in rules.values():
        body = re.sub(r'%[sx]?"[^"]*"|"[^"]*"', "", body)
        used |= {t for t in re.findall(r"[A-Za-z][A-Za-z0-9-]*", body) if t in CORE and t not in rules}
    alts = {r: [a.strip() for a in re.split(r'/(?=(?:[^"]*"[^"]*")*[^"]*$)', rules[r])] for r in ("title",)}
    return {"rules": order, "incremental": incremental, "core_rules_used": sorted(used), "alternatives": alts}


# ================================================================ JSON, JSONC, TOML

def jsonc_to_json(s: str) -> str:
    out, i, n = [], 0, len(s)
    while i < n:
        c = s[i]
        if c == '"':
            j = i + 1
            while s[j] != '"':
                j += 2 if s[j] == "\\" else 1
            out.append(s[i:j + 1])
            i = j + 1
        elif s.startswith("//", i):
            i = s.find("\n", i)
            i = n if i < 0 else i
        elif s.startswith("/*", i):
            i = s.index("*/", i) + 2
            out.append(" ")
        else:
            out.append(c)
            i += 1
    t = "".join(out)
    res, i = [], 0
    while i < len(t):  # drop commas that only whitespace separates from } or ]
        c = t[i]
        if c == '"':
            j = i + 1
            while t[j] != '"':
                j += 2 if t[j] == "\\" else 1
            res.append(t[i:j + 1])
            i = j + 1
            continue
        if c == "," and re.match(r"\s*[}\]]", t[i + 1:]):
            i += 1
            continue
        res.append(c)
        i += 1
    return "".join(res)


def no_dups(pairs):
    keys = [k for k, _ in pairs]
    check(len(keys) == len(set(keys)), f"duplicate key in {keys}")
    return dict(pairs)


def tag(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: tag(x) for k, x in v.items()}
    if isinstance(v, list):
        return [tag(x) for x in v]
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return {"$float": "nan" if math.isnan(v) else "inf" if v > 0 else "-inf"}
    if isinstance(v, datetime.datetime):
        return {"$datetime": v.isoformat()} if v.tzinfo else {"$datetime_local": v.isoformat()}
    if isinstance(v, datetime.date):
        return {"$date": v.isoformat()}
    if isinstance(v, datetime.time):
        return {"$time": v.isoformat(timespec="microseconds")}
    return v


# ================================================================ YAML (the constructs these files use)

class YamlError(Exception):
    pass


def resolve(s: str, schema: str) -> Any:
    if schema == "1.2":
        if re.fullmatch(r"~|null|Null|NULL|", s):
            return None
        if re.fullmatch(r"true|True|TRUE", s):
            return True
        if re.fullmatch(r"false|False|FALSE", s):
            return False
        if re.fullmatch(r"[-+]?[0-9]+", s):
            return int(s, 10)
        if re.fullmatch(r"0o[0-7]+", s):
            return int(s[2:], 8)
        if re.fullmatch(r"0x[0-9a-fA-F]+", s):
            return int(s[2:], 16)
        if re.fullmatch(r"[-+]?(\.[0-9]+|[0-9]+(\.[0-9]*)?)([eE][-+]?[0-9]+)?", s):
            return float(s)
        if re.fullmatch(r"[-+]?\.(inf|Inf|INF)", s):
            return -math.inf if s[0] == "-" else math.inf
        if re.fullmatch(r"\.(nan|NaN|NAN)", s):
            return math.nan
        return s
    # YAML 1.1 types as PyYAML's resolver implements them
    if re.fullmatch(r"~|null|Null|NULL|", s):
        return None
    if re.fullmatch(r"yes|Yes|YES|true|True|TRUE|on|On|ON", s):
        return True
    if re.fullmatch(r"no|No|NO|false|False|FALSE|off|Off|OFF", s):
        return False
    t = s.replace("_", "")
    if re.fullmatch(r"[-+]?0b[01]+", t):
        return int(t.replace("0b", ""), 2)
    if re.fullmatch(r"[-+]?0x[0-9a-fA-F]+", t):
        return int(t.replace("0x", ""), 16)
    if re.fullmatch(r"[-+]?0[0-7]+", t):
        return int(t, 8)
    if re.fullmatch(r"[-+]?(0|[1-9][0-9]*)", t):
        return int(t)
    if re.fullmatch(r"[-+]?[1-9][0-9]*(:[0-5]?[0-9])+", t):
        v = 0
        for part in t.lstrip("+-").split(":"):
            v = v * 60 + int(part)
        return -v if t[0] == "-" else v
    if re.fullmatch(r"[-+]?([0-9][0-9]*)?\.[0-9.]*([eE][-+][0-9]+)?", t) and t not in (".", "+.", "-."):
        return float(t)
    if re.fullmatch(r"[-+]?\.(inf|Inf|INF)", s):
        return -math.inf if s[0] == "-" else math.inf
    if re.fullmatch(r"\.(nan|NaN|NAN)", s):
        return math.nan
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", s):
        return datetime.date.fromisoformat(s)
    return s


DQ_ESC = {"n": "\n", "t": "\t", "\\": "\\", '"': '"', "/": "/", "0": "\0", "r": "\r", " ": " "}


def quoted(s: str) -> Tuple[str, int]:
    """A quoted scalar at the start of s: (value, length used)."""
    if s[0] == "'":
        i, out = 1, []
        while True:
            if s[i] == "'":
                if s[i + 1:i + 2] == "'":
                    out.append("'")
                    i += 2
                    continue
                return "".join(out), i + 1
            out.append(s[i])
            i += 1
    i, out = 1, []
    while s[i] != '"':
        if s[i] == "\\":
            e = s[i + 1]
            if e == "u":
                out.append(chr(int(s[i + 2:i + 6], 16)))
                i += 6
                continue
            out.append(DQ_ESC[e])
            i += 2
            continue
        out.append(s[i])
        i += 1
    return "".join(out), i + 1


class Yaml:
    def __init__(self, text: str, schema: str) -> None:
        self.schema = schema
        self.anchors: Dict[str, Any] = {}
        self.lines = text.split("\n")
        for n, ln in enumerate(self.lines):
            if re.match(r"^ *\t", ln):
                raise YamlError(f"tab in indentation on line {n + 1}")

    def documents(self) -> List[Any]:
        docs, cur = [], []
        for ln in self.lines:
            if ln in ("---", "..."):
                if any(x.strip() and not x.lstrip().startswith("#") for x in cur):
                    docs.append(cur)
                cur = []
            else:
                cur.append(ln)
        if any(x.strip() and not x.lstrip().startswith("#") for x in cur):
            docs.append(cur)
        out = []
        for d in docs:
            self.L = d
            self.i = 0
            self.skip()
            out.append(self.node(self.indent(self.L[self.i])))
        return out

    @staticmethod
    def indent(ln: str) -> int:
        return len(ln) - len(ln.lstrip(" "))

    @staticmethod
    def uncomment(s: str) -> str:
        q = None
        for k, c in enumerate(s):
            if q:
                if c == q:
                    q = None
            elif c in "\"'" and (k == 0 or s[k - 1] in " [{,:"):
                q = c
            elif c == "#" and (k == 0 or s[k - 1] == " "):
                return s[:k].rstrip()
        return s.rstrip()

    def skip(self) -> None:
        while self.i < len(self.L) and (not self.L[self.i].strip() or self.L[self.i].lstrip().startswith("#")):
            self.i += 1

    def node(self, ind: int) -> Any:
        ln = self.uncomment(self.L[self.i])
        body = ln[ind:]
        if body == "-" or body.startswith("- "):
            return self.seq(ind)
        if self.key_split(body) is not None:
            return self.mapping(ind)
        self.i += 1
        return self.value(body, ind - 1)

    def key_split(self, body: str) -> Optional[Tuple[Any, str]]:
        if body.startswith(("\"", "'")):
            k, n = quoted(body)
            if body[n:n + 1] == ":" and body[n + 1:n + 2] in ("", " "):
                return k, body[n + 1:].strip()
            return None
        if body.startswith(("[", "{")):
            return None
        m = re.match(r"^([^#:][^:]*?|<<)\s*:(?: (.*)|$)", body)
        if not m:
            return None
        k = m.group(1)
        return (k if k == "<<" else self.scalar(k)), (m.group(2) or "").strip()

    def scalar(self, s: str) -> Any:
        if s.startswith(("\"", "'")):
            return quoted(s)[0]
        return resolve(s, self.schema)

    def seq(self, ind: int) -> List:
        out = []
        while self.i < len(self.L):
            self.skip()
            if self.i >= len(self.L):
                break
            ln = self.uncomment(self.L[self.i])
            if self.indent(ln) != ind or not (ln[ind:] == "-" or ln[ind:].startswith("- ")):
                break
            rest = ln[ind + 2:]
            if not rest.strip():
                self.i += 1
                self.skip()
                out.append(self.node(self.indent(self.L[self.i])))
            elif self.key_split(rest.lstrip()) is not None and not rest.lstrip().startswith(("&", "*")):
                self.L[self.i] = " " * (ind + 2) + rest  # "- key: v" is a mapping indented by two
                out.append(self.mapping(ind + 2))
            else:
                self.i += 1
                out.append(self.value(rest.strip(), ind))
        return out

    def mapping(self, ind: int) -> Dict:
        out: Dict[Any, Any] = {}
        merged: Dict[Any, Any] = {}
        while self.i < len(self.L):
            self.skip()
            if self.i >= len(self.L):
                break
            ln = self.uncomment(self.L[self.i])
            if self.indent(ln) != ind:
                break
            kv = self.key_split(ln[ind:])
            if kv is None:
                break
            k, rest = kv
            self.i += 1
            v = self.value(rest, ind)
            if k == "<<":
                for src in (v if isinstance(v, list) else [v]):
                    merged.update(src)
                continue
            if k in out:
                raise YamlError(f"duplicate key {k!r}")
            out[k] = v
        return {**{k: v for k, v in merged.items() if k not in out}, **out}

    def value(self, rest: str, ind: int) -> Any:
        anchor = None
        m = re.match(r"^&(\S+)\s*(.*)$", rest)
        if m:
            anchor, rest = m.group(1), m.group(2)
        if rest.startswith("*"):
            return self.anchors[rest[1:]]
        if rest.startswith(("|", ">")):
            v = self.block_scalar(rest, ind)
        elif rest.startswith(("[", "{")):
            v, n = self.flow(rest, 0)
            check(not rest[n:].strip(), "text after a flow collection")
        elif rest == "":
            self.skip()
            if self.i < len(self.L) and self.indent(self.L[self.i]) > ind:
                v = self.node(self.indent(self.L[self.i]))
            elif self.i < len(self.L) and self.indent(self.L[self.i]) == ind and self.L[self.i][ind:].startswith("- "):
                v = self.seq(ind)
            else:
                v = None
        elif rest.startswith(("\"", "'")):
            v = quoted(rest)[0]
        else:
            parts = [rest]  # a plain scalar may continue on more-indented lines
            while self.i < len(self.L) and self.L[self.i].strip() and self.indent(self.L[self.i]) > ind \
                    and self.key_split(self.L[self.i].strip()) is None:
                parts.append(self.uncomment(self.L[self.i]).strip())
                self.i += 1
            v = self.scalar(" ".join(parts)) if len(parts) == 1 else " ".join(parts)
        if anchor:
            self.anchors[anchor] = v
        return v

    def block_scalar(self, header: str, ind: int) -> str:
        style, chomp = header[0], header[1:2]
        body = []
        while self.i < len(self.L) and (not self.L[self.i].strip() or self.indent(self.L[self.i]) > ind):
            body.append(self.L[self.i])
            self.i += 1
        first = next((b for b in body if b.strip()), "")
        bi = self.indent(first)
        lines = [b[bi:] if b.strip() else "" for b in body]
        n = len(lines)
        while n and lines[n - 1] == "":
            n -= 1
        content, trailing = lines[:n], lines[n:]
        if style == "|":
            text = "\n".join(content)
        else:
            text, prev_blank = "", True
            for ln in content:
                if ln == "":
                    text += "\n"
                    prev_blank = True
                else:
                    text += ("" if prev_blank else " ") + ln
                    prev_blank = False
        if chomp == "-":
            return text
        if chomp == "+":
            return text + "\n" + "\n" * len(trailing)
        return text + "\n"

    def flow(self, s: str, i: int) -> Tuple[Any, int]:
        close = "]" if s[i] == "[" else "}"
        seq = s[i] == "["
        out: Any = [] if seq else {}
        i += 1
        while True:
            while s[i] == " ":
                i += 1
            if s[i] == close:
                return out, i + 1
            if s[i] in "[{":
                v, i = self.flow(s, i)
            elif s[i] in "\"'":
                v, n = quoted(s[i:])
                i += n
            else:
                m = re.match(r"[^,\]}:]*(?::(?! )[^,\]}:]*)*", s[i:])
                tok = m.group(0).strip()
                i += m.end()
                v = self.scalar(tok)
            while s[i] == " ":
                i += 1
            if not seq:
                check(s[i] == ":", "flow mapping without ':'")
                i += 1
                while s[i] == " ":
                    i += 1
                if s[i] in "[{":
                    val, i = self.flow(s, i)
                elif s[i] in "\"'":
                    val, n = quoted(s[i:])
                    i += n
                else:
                    m = re.match(r"[^,\]}]*", s[i:])
                    val = self.scalar(m.group(0).strip())
                    i += m.end()
                out[v] = val
            else:
                out.append(v)
            while s[i] == " ":
                i += 1
            if s[i] == ",":
                i += 1


def yaml_json(v: Any) -> Any:
    if isinstance(v, dict):
        return {("$true_key" if k is True else k): yaml_json(x) for k, x in v.items()}
    if isinstance(v, list):
        return [yaml_json(x) for x in v]
    return tag(v)


# ================================================================ small configuration formats

def dotenv_parse(text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    i, n = 0, len(text)
    while i < n:
        m = re.compile(r"[ \t]*(?:export[ \t]+)?([A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*").match(text, i)
        if not m:
            j = text.find("\n", i)
            check(text[i:j if j >= 0 else n].strip() == "" or text[i:].lstrip().startswith("#"),
                  f"unparsable .env line {text[i:j]!r}")
            i = n if j < 0 else j + 1
            continue
        key, i = m.group(1), m.end()
        if i < n and text[i] in "'\"":
            q = text[i]
            j, val = i + 1, []
            while text[j] != q:
                if text[j] == "\\" and (q == '"' or text[j + 1] in "\\'"):
                    e = text[j + 1]
                    val.append({"n": "\n", "t": "\t", "r": "\r"}.get(e, e) if q == '"' else e)
                    j += 2
                    continue
                val.append(text[j])
                j += 1
            out[key] = "".join(val)
            j = text.find("\n", j)
            i = n if j < 0 else j + 1
        else:
            j = text.find("\n", i)
            line = text[i:n if j < 0 else j]
            line = re.sub(r"\s+#.*$", "", line)
            out[key] = line.strip()
            i = n if j < 0 else j + 1
    return out


def dotenv_interpolate(vals: Dict[str, str], text: str) -> Dict[str, str]:
    single = set(re.findall(r"(?m)^(?:export\s+)?(\w+)='", text))
    return {k: (v if k in single else re.sub(r"\$\{(\w+)\}", lambda m: vals.get(m.group(1), ""), v))
            for k, v in vals.items()}


def os_release(text: str) -> Dict[str, str]:
    out = {}
    for ln in text.split("\n"):
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        k, v = ln.split("=", 1)
        if v[:1] == '"':
            check(v.endswith('"'), "unterminated double quote")
            v = re.sub(r'\\([\\"$`])', r"\1", v[1:-1])
        elif v[:1] == "'":
            check(v.endswith("'"), "unterminated single quote")
            v = v[1:-1]
        out[k] = v
    return out


def sysctl(text: str) -> List:
    out = []
    for ln in text.split("\n"):
        ln = ln.strip()
        if not ln or ln[0] in "#;":
            continue
        ignore = ln.startswith("-")
        k, v = ln.lstrip("-").split("=", 1)
        out.append([k.strip().replace("/", "."), v.strip(), ignore])
    return out


TWO_WORD = ("start on", "stop on", "oom score", "respawn limit", "normal exit", "kill timeout", "kill signal")


def upstart(text: str) -> List:
    out, lines, i = [], text.split("\n"), 0
    while i < len(lines):
        ln = lines[i]
        if not ln.strip() or ln.lstrip().startswith("#"):
            i += 1
            continue
        m = re.match(r"^((?:pre-start|post-start|pre-stop|post-stop) )?script\s*$", ln)
        if m:
            j = lines.index("end script", i)
            out.append([ln.strip(), "".join(x + "\n" for x in lines[i + 1:j])])
            i = j + 1
            continue
        while ln.endswith("\\") or ln.count("(") > ln.count(")"):
            i += 1
            nxt = lines[i].lstrip()
            ln = ln[:-1] + nxt if ln.endswith("\\") else ln + " " + nxt
        i += 1
        name = next((w for w in TWO_WORD if ln.startswith(w + " ") or ln == w), ln.split()[0])
        val = ln[len(name):].strip()
        if name in ("description", "author") and val.startswith('"'):
            val = val[1:-1]
        out.append([name, val])
    return out


def seccomp(text: str) -> Dict:
    out = {"includes": [], "frequency": [], "rules": []}
    for ln in text.split("\n"):
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        if ln.startswith("@include "):
            out["includes"].append(ln.split(None, 1)[1])
        elif ln.startswith("@frequency "):
            out["frequency"].append(ln.split(None, 1)[1])
        else:
            name, rule = (x.strip() for x in ln.split(":", 1))
            m = re.match(r"^(.*?);\s*return\s+(\w+)$", rule)
            out["rules"].append([name, m.group(1).strip(), m.group(2)] if m else [name, rule, None])
    return out


def alsa_parse(text: str) -> Dict:
    s, n = text, len(text)
    pos = [0]

    def ws() -> None:
        while pos[0] < n:
            c = s[pos[0]]
            if c.isspace():
                pos[0] += 1
            elif c == "#":
                while pos[0] < n and s[pos[0]] != "\n":
                    pos[0] += 1
            else:
                return

    def string() -> str:
        q = s[pos[0]]
        i, out = pos[0] + 1, []
        while s[i] != q:
            if s[i] == "\\":
                out.append(s[i + 1])
                i += 2
            else:
                out.append(s[i])
                i += 1
        pos[0] = i + 1
        return "".join(out)

    def word() -> str:
        m = re.compile(r"[^\s{}\[\]=;,#'\"]+").match(s, pos[0])
        pos[0] = m.end()
        return m.group(0)

    def ident() -> List[str]:
        parts, cur = [], ""
        while pos[0] < n and not s[pos[0]].isspace() and s[pos[0]] not in "{}[]=;,#":
            if s[pos[0]] in "'\"":
                cur += string()
            elif s[pos[0]] == ".":
                parts.append(cur)
                cur = ""
                pos[0] += 1
            else:
                m = re.compile(r"[^\s{}\[\]=;,#'\".]+").match(s, pos[0])
                cur += m.group(0)
                pos[0] = m.end()
        parts.append(cur)
        return parts

    def value() -> Any:
        ws()
        c = s[pos[0]]
        if c == "{":
            pos[0] += 1
            return compound("}")
        if c == "[":
            pos[0] += 1
            arr = []
            while True:
                ws()
                if s[pos[0]] == "]":
                    pos[0] += 1
                    return arr
                if s[pos[0]] in ",;":
                    pos[0] += 1
                    continue
                arr.append(value())
        if c in "'\"":
            return string()
        w = word()
        return int(w) if re.fullmatch(r"-?\d+", w) else w

    def compound(end: Optional[str]) -> Dict:
        out: Dict[str, Any] = {}
        while True:
            ws()
            if pos[0] >= n:
                check(end is None, "unclosed compound")
                return out
            if s[pos[0]] == end:
                pos[0] += 1
                return out
            if s[pos[0]] in ",;":
                pos[0] += 1
                continue
            path = ident()
            ws()
            if s[pos[0]] == "=":
                pos[0] += 1
            v = value()
            d = out
            for p in path[:-1]:
                d = d.setdefault(p, {})
            if isinstance(v, dict) and isinstance(d.get(path[-1]), dict):
                d[path[-1]].update(v)
            else:
                d[path[-1]] = v

    return compound(None)


def xorg(text: str) -> List:
    out, cur = [], None
    for ln in text.split("\n"):
        toks = shlex.split(ln, comments=True)
        if not toks:
            continue
        if toks[0] == "Section":
            cur = {"section": toks[1], "entries": []}
        elif toks[0] == "EndSection":
            out.append(cur)
            cur = None
        else:
            cur["entries"].append(toks)
    check(cur is None, "unterminated Section")
    return out


def nft(text: str) -> Dict:
    out = {"defines": {}, "tables": []}
    table = chain = None
    in_set = False
    for ln in text.split("\n"):
        ln = re.sub(r'#(?=(?:[^"]*"[^"]*")*[^"]*$).*$', "", ln).strip()
        if not ln:
            continue
        m = re.match(r"^define (\w+) = (.+)$", ln)
        if m:
            out["defines"][m.group(1)] = m.group(2)
        elif (m := re.match(r"^table (\w+) (\w+) \{$", ln)):
            table = {"family": m.group(1), "name": m.group(2), "sets": [], "chains": []}
        elif (m := re.match(r"^set (\w+) \{$", ln)):
            table["sets"].append(m.group(1))
            in_set = True
        elif (m := re.match(r"^chain (\w+) \{$", ln)):
            chain = {"name": m.group(1), "type": None, "hook": None, "priority": None, "policy": None, "rules": 0}
        elif ln == "}":
            if in_set:
                in_set = False
            elif chain is not None:
                table["chains"].append(chain)
                chain = None
            else:
                out["tables"].append(table)
                table = None
        elif in_set:
            continue
        elif chain is not None:
            m = re.match(r"^type (\w+) hook (\w+) priority (\S+);\s*policy (\w+);$", ln)
            if m:
                chain.update(type=m.group(1), hook=m.group(2), priority=m.group(3), policy=m.group(4))
            else:
                check(ln.count("{") == ln.count("}"), f"unbalanced rule {ln!r}")
                chain["rules"] += 1
        else:
            check(ln == "flush ruleset", f"unexpected top-level statement {ln!r}")
    check(table is None and chain is None, "unclosed block")
    return out


def cf_headers(text: str) -> List:
    out = []
    for ln in text.split("\n"):
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        if not ln[0].isspace():
            out.append({"pattern": ln.strip(), "set": [], "detach": []})
        elif ln.strip().startswith("!"):
            out[-1]["detach"].append(ln.strip()[1:].strip())
        else:
            k, v = ln.strip().split(":", 1)
            out[-1]["set"].append([k.strip(), v.strip()])
    return out


# ================================================================ patches

def git_blob(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def parse_patch(data: bytes) -> Dict:
    text = data.decode("utf-8")
    head, _, rest = text.partition("\n\n")
    hdrs: Dict[str, str] = {}
    for ln in head.split("\n")[1:]:
        if ln[:1] in " \t":
            hdrs[last] += ln  # noqa: F821 (folded header line)
        else:
            last, v = ln.split(": ", 1)
            hdrs[last] = v
    decoded = "".join(p.decode(c or "ascii") if isinstance(p, bytes) else p
                      for p, c in email.header.decode_header(hdrs["From"]))
    subject = re.sub(r"^\[PATCH[^\]]*\]\s*", "", hdrs["Subject"])
    files = []
    stat = re.search(r"(\d+) files? changed, (\d+) insertions?\(\+\), (\d+) deletions?\(-\)", rest)
    for sec in re.split(r"(?m)^(?=diff --git )", rest)[1:]:
        lines = sec.split("\n")
        m = re.match(r"diff --git a/(\S+) b/(\S+)", lines[0])
        f = {"old": m.group(1), "new": m.group(2), "status": "M", "hunks": [], "index": None, "mode": None}
        k = 1
        while k < len(lines) and not lines[k].startswith("@@"):
            ln = lines[k]
            if ln.startswith("new file mode"):
                f["status"], f["old"], f["mode"] = "A", None, ln.split()[-1]
            elif ln.startswith("deleted file mode"):
                f["status"], f["new"] = "D", None
            elif ln.startswith("rename from"):
                f["status"] = "R"
            elif ln.startswith("index "):
                f["index"] = ln.split()[1].split("..")
            k += 1
        while k < len(lines):
            m = re.match(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", lines[k])
            if not m:
                break
            hunk = {"old_start": int(m.group(1)), "old_len": int(m.group(2) or 1), "new_len": int(m.group(4) or 1),
                    "lines": []}
            k += 1
            while k < len(lines) and lines[k][:1] in (" ", "+", "-", "\\"):
                if lines[k].startswith("-- ") and k + 1 < len(lines) and re.match(r"^\d+\.\d+", lines[k + 1]):
                    break  # the format-patch signature
                hunk["lines"].append(lines[k])
                k += 1
            f["hunks"].append(hunk)
        files.append(f)
    return {"author": decoded, "subject": subject, "files": files,
            "stat": [int(stat.group(i)) for i in (1, 2, 3)] if stat else None}


def apply_patch(p: Dict, before: Dict[str, bytes]) -> Dict[str, bytes]:
    tree = dict(before)
    for f in p["files"]:
        if f["status"] == "R" and not f["hunks"]:
            tree[f["new"]] = tree.pop(f["old"])
            continue
        old = tree.pop(f["old"]).decode() if f["old"] else ""
        if f["index"]:
            check(f["index"][0] == "0000000" if f["status"] == "A" else git_blob(old.encode()).startswith(f["index"][0]),
                  f"{f['old']}: index line does not match the old blob")
        src = old.splitlines(keepends=True)
        out: List[str] = []
        pos = 0
        for h in f["hunks"]:
            start = h["old_start"] - 1 if h["old_len"] else h["old_start"]
            out += src[pos:start]
            pos = start
            olds, news = [], []
            for ln in h["lines"]:
                if ln.startswith("\\"):
                    target = news if last == "+" else olds if last == "-" else None  # noqa: F821
                    if last == " ":  # noqa: F821
                        olds[-1] = olds[-1][:-1]
                        news[-1] = news[-1][:-1]
                    else:
                        target[-1] = target[-1][:-1]
                    continue
                last = ln[0]
                body = ln[1:] + "\n"
                if ln[0] in " -":
                    olds.append(body)
                if ln[0] in " +":
                    news.append(body)
            check(len(olds) == h["old_len"] and len(news) == h["new_len"], "hunk line counts")
            check(src[pos:pos + len(olds)] == olds, f"{f['old']}: hunk context does not match")
            out += news
            pos += len(olds)
        out += src[pos:]
        if f["new"]:
            new = "".join(out).encode()
            if f["index"]:
                check(git_blob(new).startswith(f["index"][1]), f"{f['new']}: index line does not match the new blob")
            tree[f["new"]] = new
    return tree


def tree_of(base: str) -> Dict[str, bytes]:
    root = os.path.join(OUT, base)
    out = {}
    for dp, _, fs in os.walk(root):
        for fn in fs:
            full = os.path.join(dp, fn)
            out[os.path.relpath(full, root).replace(os.sep, "/")] = raw(os.path.relpath(full, OUT))
    return out


# ================================================================ Gentoo, checksums

def ebuild_facts(rel: str, text: str) -> Dict:
    parts = rel.split("/")
    cat, pn_dir, fname = parts[-3], parts[-2], parts[-1][:-len(".ebuild")]
    m = re.fullmatch(r"(.+?)-(\d+(?:\.\d+)*[a-z]?(?:_(?:alpha|beta|pre|rc|p)\d*)*)(?:-r(\d+))?", fname)
    pn, pv, rev = m.group(1), m.group(2), m.group(3)
    check(pn == pn_dir, "package directory differs from PN")
    vm = re.fullmatch(r"(\d+(?:\.\d+)*)([a-z]?)((?:_(?:alpha|beta|pre|rc|p)\d*)*)", pv)
    sufs = [[s, int(n) if n else 0] for s, n in re.findall(r"_(alpha|beta|pre|rc|p)(\d*)", vm.group(3))]
    pr = f"r{rev or 0}"
    expand = {"P": f"{pn}-{pv}", "PN": pn, "PV": pv, "PR": pr}
    vars_: Dict[str, str] = {}
    for vm2 in re.finditer(r'(?m)^([A-Z_]+)=(?:"((?:[^"\\]|\\.)*)"|(\S*))', text):
        vars_[vm2.group(1)] = vm2.group(2) if vm2.group(2) is not None else vm2.group(3)
    sub = lambda s: re.sub(r"\$\{(\w+)\}", lambda x: expand.get(x.group(1), x.group(0)), s)  # noqa: E731
    src = sub(vars_["SRC_URI"]).split()
    always, depth = [], 0
    for k, tok in enumerate(src):
        if tok == "(":
            depth += 1
        elif tok == ")":
            depth -= 1
        elif depth == 0 and "://" in tok:
            always.append(src[k + 2] if k + 1 < len(src) and src[k + 1] == "->" else tok.rsplit("/", 1)[-1])
    return {"category": cat, "PN": pn, "PV": pv, "PR": pr, "PVR": pv + (f"-r{rev}" if rev else ""), "P": f"{pn}-{pv}",
            "version": {"numbers": [int(x) for x in vm.group(1).split(".")], "letter": vm.group(2) or None,
                        "suffixes": sufs, "revision": int(rev or 0)},
            "vars": {"EAPI": vars_["EAPI"], "LICENSE": vars_["LICENSE"], "SLOT": vars_["SLOT"],
                     "KEYWORDS": vars_["KEYWORDS"].split(),
                     "IUSE": [[u.lstrip("+-"), u.startswith("+")] for u in vars_["IUSE"].split()], "SRC_URI": src},
            "inherit": re.search(r"(?m)^inherit (.+)$", text).group(1).split(),
            "functions": re.findall(r"(?m)^(\w+)\(\)\s*\{", text), "distfiles_always": always}


def sums(rel: str, data: bytes) -> List:
    base = os.path.dirname(rel)
    out = []
    for ln in data.decode("ascii").split("\n"):
        ln = ln.rstrip("\r")
        if not ln:
            continue
        m = re.fullmatch(r"(SHA\d+|BLAKE2b) \((.+)\) = ([0-9a-fA-F]+)", ln)
        if m:
            algo, name, h, mode = m.group(1).lower(), m.group(2), m.group(3), "tag"
        else:
            m = re.fullmatch(r"([0-9a-fA-F]+) ([ *])(.+)", ln)
            h, mode, name = m.group(1), "binary" if m.group(2) == "*" else "text", m.group(3)
            algo = {128: "sha512", 64: "sha256"}[len(h)]
        got = hashlib.new(algo, raw(f"{base}/{name}")).hexdigest()
        check(got == h.lower(), f"{name}: {algo} does not match")
        out.append([name, mode])
    return out


# ================================================================ logs

def render_serial(data: bytes) -> Dict:
    text = data.replace(b"\x00", b"").decode("utf-8", errors="replace")
    lines = text.split("\n")
    rendered = []
    for ln in lines:
        ln = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", ln)
        if ln.endswith("\r"):
            ln = ln[:-1]
        cur = ""
        for seg in ln.split("\r"):
            cur = seg + cur[len(seg):]
        rendered.append(cur)
    return {"lines": len(lines), "nul_bytes": data.count(b"\x00"),
            "ansi_sequences": len(re.findall(rb"\x1b\[[0-9;]*[A-Za-z]", data)),
            "bare_carriage_returns": len(re.findall(rb"\r(?!\n)", data)),
            "invalid_utf8_bytes": text.count("\ufffd"), "final_newline": data.endswith(b"\n"), "rendered": rendered}


def syslog(data: bytes) -> List:
    out = []
    for ln in data.split(b"\n"):
        if not ln:
            continue
        m = re.match(rb"^<(\d{1,3})>1 (\S+) (\S+) (\S+) (\S+) (\S+) ", ln + b" ")
        if m:
            pri = int(m.group(1))
            nil = lambda b: None if b == b"-" else b.decode()  # noqa: E731
            rest = (ln + b" ")[m.end():]
            sd = []
            if rest.startswith(b"-"):
                rest = rest[2:]
            else:
                while rest.startswith(b"["):
                    i, depth, q = 1, 0, False
                    while True:
                        c = rest[i:i + 1]
                        if c == b"\\":
                            i += 2
                            continue
                        if c == b'"':
                            q = not q
                        elif c == b"]" and not q:
                            break
                        i += 1
                    elem = rest[1:i].decode()
                    sid, _, params = elem.partition(" ")
                    sd.append([sid, [[k, re.sub(r'\\(["\\\]])', r"\1", v)]
                                     for k, v in re.findall(r'(\S+?)="((?:[^"\\]|\\.)*)"', params)]])
                    rest = rest[i + 1:]
                rest = rest[1:] if rest.startswith(b" ") else rest
            rest = rest[:-1] if rest.endswith(b" ") else rest
            bom = rest.startswith(b"\xef\xbb\xbf")
            msg = rest[3:] if bom else rest
            out.append({"format": "rfc5424", "facility": pri // 8, "severity": pri % 8, "version": 1,
                        "timestamp": nil(m.group(2)), "hostname": nil(m.group(3)), "app": nil(m.group(4)),
                        "procid": nil(m.group(5)), "msgid": nil(m.group(6)), "sd": sd,
                        "msg": msg.decode() if msg else None, "msg_bom": bom})
            continue
        m = re.match(rb"^<(\d{1,3})>([A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d) (\S+) ([^:\[\s]+)(?:\[\d+\])?: (.*)$", ln)
        check(m is not None, f"unparsable syslog line {ln[:40]!r}")
        pri = int(m.group(1))
        out.append({"format": "rfc3164", "facility": pri // 8, "severity": pri % 8, "timestamp": m.group(2).decode(),
                    "hostname": m.group(3).decode(), "tag": m.group(4).decode(), "msg": m.group(5).decode()})
    return out


# ================================================================ per-kind checks

def v_outline(it: Dict, data: bytes) -> None:
    k = it["kind"]
    exp = it["expect"]["outline"]
    # every one of these formats treats CRLF as a line end; HTML and XML carry their own encoding
    text = decode(data).replace("\r\n", "\n") if k not in ("html", "docbook") else ""
    if k in ("markdown", "mdx"):
        got = md_outline(text, mdx=k == "mdx")
    elif k == "rst":
        got = rst_outline(text)
    elif k == "asciidoc":
        got = adoc_outline(text)
    elif k == "man":
        got = man_outline(text)
    elif k == "docbook":
        got = docbook_outline(data)
    else:
        got, cs = html_outline(data)
        if "declared_charset" in it["expect"]:
            same(cs, it["expect"]["declared_charset"], "declared charset")
            check(not _is_utf8(data), "a windows-1252 page that is also valid UTF-8 tests nothing")
    same(got, exp, "outline")


def _is_utf8(b: bytes) -> bool:
    try:
        b.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def v_rfc(it: Dict, data: bytes) -> None:
    f = rfc_facts(decode(data))
    e = it["expect"]
    same([f["pages"], f["toc_entries"], f["sections"]], [e["pages"], e["toc_entries"], e["sections"]], "RFC layout")
    check(e["joined_sentence"] in f["joined"], "sentence split by the page break does not join up")


def v_yaml(it: Dict, data: bytes) -> None:
    text = decode(data)
    if not it["valid"]:
        try:
            Yaml(text, "1.2").documents()
        except YamlError:
            return
        raise Bad("an invalid YAML file was accepted")
    for schema in ("1.1", "1.2"):
        got = yaml_json(Yaml(text, schema).documents())
        same(got, it["expect"][f"yaml_{schema.replace('.', '_')}"], f"YAML {schema}")


def v_toml(it: Dict, data: bytes) -> None:
    if not it["valid"]:
        try:
            tomllib.loads(decode(data))
        except tomllib.TOMLDecodeError:
            return
        raise Bad("an invalid TOML file was accepted")
    same(tag(tomllib.loads(decode(data))), it["expect"]["value"], "TOML value")


def v_ini(it: Dict, data: bytes) -> None:
    cp = configparser.ConfigParser(interpolation=None)
    cp.read_string(decode(data))
    e = it["expect"]
    same(cp.sections(), e["sections"], "sections")
    same({s: dict(cp[s]) for s in ["DEFAULT"] + cp.sections()}, e["raw"], "raw values")
    ci = configparser.ConfigParser()
    ci.read_string(decode(data))
    for sec, kv in e["interpolated"].items():
        same({k: ci[sec][k] for k in kv}, kv, "interpolated values")


def v_dotenv(it: Dict, data: bytes) -> None:
    text = decode(data)
    vals = dotenv_parse(text)
    same(vals, it["expect"]["values"], "values")
    inter = dotenv_interpolate(vals, text)
    same({k: inter[k] for k in it["expect"]["interpolated"]}, it["expect"]["interpolated"], "interpolated")


def v_patch(it: Dict, data: bytes) -> None:
    p = parse_patch(data)
    e = it["expect"]
    same([p["author"], p["subject"]], [e["author"], e["subject"]], "author and subject")
    files = [{k: f[k] for k in ("status", "old", "new")} | ({"mode": f["mode"]} if f["mode"] else {}) for f in p["files"]]
    same(files, e["files"], "files")
    plus = sum(1 for f in p["files"] for h in f["hunks"] for ln in h["lines"] if ln[:1] == "+")
    minus = sum(1 for f in p["files"] for h in f["hunks"] for ln in h["lines"] if ln[:1] == "-")
    same([plus, minus], [e["insertions"], e["deletions"]], "lines added and removed")
    same(p["stat"], [len(e["files"]), e["insertions"], e["deletions"]], "diffstat summary line")
    after = apply_patch(p, tree_of(e["applies_to"]))
    same(sorted(after), sorted(tree_of(e["result"])), "files after applying")
    for name, content in tree_of(e["result"]).items():
        check(after[name] == content, f"{name} differs after applying the patch")


def v_ebuild(it: Dict, data: bytes) -> None:
    same(ebuild_facts(it["file"], decode(data)), it["expect"], "ebuild")


def v_gentoo_manifest(it: Dict, data: bytes) -> None:
    got = []
    for ln in data.decode("ascii").splitlines():
        t = ln.split()
        h = dict(zip(t[3::2], t[4::2]))
        name, size = t[1], int(t[2])
        target = next(e[2] for e in it["expect"]["entries"] if e[1] == name)
        d = raw(target)
        check(size == len(d) and h["BLAKE2B"] == hashlib.blake2b(d).hexdigest()
              and h["SHA512"] == hashlib.sha512(d).hexdigest(), f"{name}: size or hash")
        got.append([t[0], name, target])
    same(got, it["expect"]["entries"], "entries")


def v_tar(it: Dict, data: bytes) -> None:
    with tarfile.open(os.path.join(OUT, it["file"])) as tf:
        same([[m.name + ("/" if m.isdir() else ""), "dir" if m.isdir() else "file"] for m in tf.getmembers()],
             it["expect"]["members"], "members")


def v_powershell(it: Dict, data: bytes) -> None:
    e = it["expect"]
    text = decode(data)
    for var, line in e["lines"].items():
        check(line in text.replace("\r\n", "\n").split("\n"), f"{var} line")
    if "windows_powershell_5_1_sees" in e:
        ansi = data.decode("cp1252").replace("\r\n", "\n").split("\n")
        for var, line in e["windows_powershell_5_1_sees"].items():
            check(line in ansi, f"{var} as Windows PowerShell 5.1 reads it")
    reads = e["windows_powershell_5_1_reads_as"]
    check({"utf-8": data[:3] == b"\xef\xbb\xbf", "utf-16-le": data[:2] == b"\xff\xfe",
           "windows-1252": data[:3] != b"\xef\xbb\xbf" and data[:2] != b"\xff\xfe"}[reads], "BOM vs 5.1 reading")


def v_shell(it: Dict, data: bytes) -> None:
    text = data.decode("utf-8")
    same(text.split("\n", 1)[0][2:], it["expect"]["shebang"], "shebang")
    check(text.startswith("#!"), "no shebang")
    if it["valid"]:
        check("\r" not in text, "carriage return in a shell script")
        same(re.findall(r"<<-?\s*'?(\w+)'?", text), it["expect"]["heredocs"], "here-documents")
    else:
        check("\r\n" in text, "the invalid script must have CRLF line ends")


CHECKS: Dict[str, Callable[[Dict, bytes], None]] = {
    "markdown": v_outline, "mdx": v_outline, "rst": v_outline, "asciidoc": v_outline, "man": v_outline,
    "docbook": v_outline, "html": v_outline, "rfc-text": v_rfc,
    "abnf": lambda it, d: same(abnf_facts(d), it["expect"], "ABNF"),
    "yaml": v_yaml, "toml": v_toml,
    "json": lambda it, d: same(json.loads(d, object_pairs_hook=no_dups), it["expect"]["value"], "JSON value"),
    "jsonc": lambda it, d: same(json.loads(jsonc_to_json(decode(d)), object_pairs_hook=no_dups),
                                it["expect"]["value"], "JSONC value"),
    "ini": v_ini, "dotenv": v_dotenv,
    "os-release": lambda it, d: (same(os_release(decode(d)), it["expect"]["values"], "values"),
                                 same(os_release(decode(d))["ID_LIKE"].split(), it["expect"]["id_like"], "ID_LIKE")),
    "lsb-release": lambda it, d: same(dict(ln.split("=", 1) for ln in decode(d).splitlines() if ln),
                                      it["expect"]["values"], "values"),
    "sysctl": lambda it, d: same(sysctl(decode(d)), it["expect"]["settings"], "settings"),
    "upstart": lambda it, d: same(upstart(decode(d)), it["expect"]["stanzas"], "stanzas"),
    "seccomp-policy": lambda it, d: same(seccomp(decode(d)), {k: it["expect"][k] for k in ("includes", "frequency", "rules")},
                                         "policy"),
    "alsa-conf": lambda it, d: same(alsa_parse(decode(d)), it["expect"]["tree"], "tree"),
    "xorg-conf": lambda it, d: same(xorg(decode(d)), it["expect"]["sections"], "sections"),
    "nftables": lambda it, d: same(nft(decode(d)), it["expect"], "ruleset"),
    "cf-headers": lambda it, d: same(cf_headers(decode(d)), it["expect"]["rules"], "rules"),
    "patch": v_patch, "patch-tree": lambda it, d: None, "ebuild": v_ebuild, "gentoo-manifest": v_gentoo_manifest,
    "tar-distfile": v_tar, "sums-payload": lambda it, d: None,
    "checksum-list": lambda it, d: same(sums(it["file"], d), it["expect"]["entries"], "entries"),
    "powershell": v_powershell, "shell": v_shell,
    "serial-log": lambda it, d: same(render_serial(d), {k: v for k, v in it["expect"].items() if k != "note"}, "log"),
    "syslog": lambda it, d: same(syslog(d), it["expect"]["records"], "records"),
}


def main() -> int:
    manifest = json.load(open(os.path.join(ROOT, "manifest.json"), encoding="utf-8"))
    on_disk = sorted(os.path.relpath(os.path.join(dp, f), OUT).replace(os.sep, "/") for dp, _, fs in os.walk(OUT)
                     for f in fs)
    failures = 0
    if on_disk != sorted(it["file"] for it in manifest["items"]):
        print("BAD  files on disk differ from the manifest")
        failures += 1
    for it in manifest["items"]:
        try:
            data = raw(it["file"])
            check(len(data) == it["bytes"] and hashlib.sha256(data).hexdigest() == it["sha256"], "file size or SHA-256")
            if "text" in it:
                same(text_props(data, it["text"]["encoding"]), it["text"], "text properties")
                if it["kind"] not in ("serial-log", "syslog", "sums-payload") and it["text"]["encoding"] != "windows-1252":
                    decode(data)  # must be valid in its encoding
            if os.name == "posix" and "mode" in it:
                # git keeps only the executable bit, and the umask decides the rest
                check(bool(os.stat(os.path.join(OUT, it["file"])).st_mode & 0o100) == bool(int(it["mode"], 8) & 0o100),
                      "executable bit")
            CHECKS[it["kind"]](it, data)
            print(f"OK   {it['kind']:<16} {it['id']}")
        except (Bad, YamlError, KeyError, ValueError, IndexError, AttributeError, TypeError, StopIteration,
                UnicodeDecodeError, ET.ParseError, configparser.Error, tarfile.TarError) as ex:
            print(f"BAD  {it['kind']:<16} {it['id']}: {type(ex).__name__}: {ex}")
            failures += 1
    if failures:
        print(f"{failures} FAILED")
        return 1
    print("ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
