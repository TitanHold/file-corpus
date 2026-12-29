#!/usr/bin/env python3
"""
make_sources.py — Write the hand-specified MIME edge-case messages in source/eml/ and their
intended content in source/expected.json.

Every byte of every message is spelled out here: headers are written as raw lines and bodies
are encoded by small local helpers, not by the email package's generator. The ground truth in
expected.json is what each message is *meant* to contain (the decoded subject, the addresses,
each part's type, charset, filename and decoded bytes), taken from the inputs below rather
than from parsing the output. That way a parser, the standard library's included, can be
checked against intent instead of against itself.

Usage:  python3 source/make_sources.py   (rewrites source/eml/ and source/expected.json)
Deterministic: fixed dates, boundaries, Message-IDs and attachment bytes.

All people and addresses are fictional and use the reserved example.com/.net/.org domains.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import quopri
import shutil
import struct
import zipfile
import zlib
from typing import Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "eml")

# ---------------------------------------------------------------- attachment payloads


def png_bytes(w: int = 4, h: int = 4) -> bytes:
    """A valid RGBA PNG with a fixed checkerboard."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    rows = b""
    for y in range(h):
        rows += b"\x00" + b"".join(
            (b"\x1f\x6f\xb4\xff" if (x + y) % 2 else b"\xff\xff\xff\xff") for x in range(w)
        )
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


def pdf_bytes(text: str) -> bytes:
    """A minimal valid one-page PDF with a correct xref table."""
    stream = f"BT /F1 18 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        info = zipfile.ZipInfo("notes/readme.txt", date_time=(2026, 1, 1, 0, 0, 0))
        info.create_system = 3
        info.compress_type = zipfile.ZIP_DEFLATED
        z.writestr(info, "Zipped attachment used by the mime-edge corpus.\n")
    return buf.getvalue()


PNG = png_bytes()
PDF_Q3 = pdf_bytes("Q3 report - example only")
PDF_DECK = pdf_bytes("Presentation draft - example only")
PDF_SCAN = pdf_bytes("Scanned invoice 4471 - example only")
ZIP = zip_bytes()

# ---------------------------------------------------------------- encoders


def b64(data: bytes) -> bytes:
    enc = base64.b64encode(data)
    return b"\n".join(enc[i:i + 76] for i in range(0, len(enc), 76)) + b"\n"


def qp(data: bytes) -> bytes:
    return quopri.encodestring(data.replace(b"\r\n", b"\n"))


def normalise(ctype: str, data: bytes) -> bytes:
    """Decoded content as hashed in the manifest. Text parts: line endings normalised to LF and
    trailing newlines removed. Everything else: exact bytes."""
    if ctype.split("/")[0] == "text":
        data = data.replace(b"\r\n", b"\n").rstrip(b"\n")
    return data

# ---------------------------------------------------------------- message model


class Leaf:
    def __init__(self, ctype: str, payload: bytes, cte: str = "7bit", *, charset: Optional[str] = None,
                 disposition: Optional[str] = None, filename: Optional[str] = None, cid: Optional[str] = None,
                 headers: Optional[List[str]] = None, cte_label: Optional[str] = None, extra: Optional[List[str]] = None):
        self.ctype, self.payload, self.cte = ctype, payload, cte
        self.charset, self.disposition, self.filename, self.cid = charset, disposition, filename, cid
        self.headers = headers  # raw override of the Content-* lines
        self.cte_label = cte_label or cte
        self.extra = extra or []

    def head(self) -> List[str]:
        if self.headers is not None:
            return list(self.headers) + self.extra
        ct = f"Content-Type: {self.ctype}"
        if self.charset:
            ct += f"; charset={self.charset}"
        if self.filename and self.disposition != "inline":
            ct += f'; name="{self.filename}"'
        lines = [ct, f"Content-Transfer-Encoding: {self.cte_label}"]
        if self.disposition:
            d = f"Content-Disposition: {self.disposition}"
            if self.filename:
                d += f'; filename="{self.filename}"'
            lines.append(d)
        if self.cid:
            lines.append(f"Content-ID: <{self.cid}>")
        return lines + self.extra

    def body(self) -> bytes:
        if self.cte == "base64":
            return b64(self.payload)
        if self.cte == "quoted-printable":
            return qp(self.payload)
        return self.payload

    def expect(self) -> Dict:
        return {
            "content_type": self.ctype,
            "charset": self.charset.strip('"').lower() if self.charset else None,
            "disposition": self.disposition,
            "filename": self.filename,
            "content_id": f"<{self.cid}>" if self.cid else None,
            "size": len(normalise(self.ctype, self.payload)),
            "sha256": hashlib.sha256(normalise(self.ctype, self.payload)).hexdigest(),
        }


class Multi:
    def __init__(self, ctype: str, boundary: str, parts: list, *, params: str = "", preamble: bytes = b"",
                 epilogue: bytes = b"", quote: bool = True):
        self.ctype, self.boundary, self.parts = ctype, boundary, parts
        self.params, self.preamble, self.epilogue, self.quote = params, preamble, epilogue, quote

    def head(self) -> List[str]:
        b = f'"{self.boundary}"' if self.quote else self.boundary
        return [f"Content-Type: {self.ctype}; boundary={b}{self.params}"]

    def body(self) -> bytes:
        out = self.preamble
        for p in self.parts:
            out += b"\n--" + self.boundary.encode() + b"\n" + render_part(p)
        return out + b"\n--" + self.boundary.encode() + b"--\n" + self.epilogue

    def tree(self) -> str:
        return self.ctype + "[" + ",".join(tree(p) for p in self.parts) + "]"


class Rfc822:
    """A message/rfc822 part holding a complete inner message."""

    def __init__(self, inner: "Msg", disposition: Optional[str] = None, filename: Optional[str] = None):
        self.inner, self.disposition, self.filename = inner, disposition, filename

    def head(self) -> List[str]:
        lines = ["Content-Type: message/rfc822"]
        if self.disposition:
            lines.append(f"Content-Disposition: {self.disposition}" + (f'; filename="{self.filename}"' if self.filename else ""))
        return lines

    def body(self) -> bytes:
        return self.inner.render(eol=b"\n")


def tree(p) -> str:
    if isinstance(p, Multi):
        return p.tree()
    if isinstance(p, Rfc822):
        return "message/rfc822[" + tree(p.inner.root) + "]"
    return p.ctype


def leaves(p) -> List[Leaf]:
    if isinstance(p, Multi):
        return [x for c in p.parts for x in leaves(c)]
    if isinstance(p, Rfc822):
        return leaves(p.inner.root)
    return [p]


def count_attachments(p) -> int:
    """Parts a mail client lists as attachments: disposition attachment, or a filename without inline."""
    if isinstance(p, Multi):
        return sum(count_attachments(c) for c in p.parts)
    if isinstance(p, Rfc822):
        return 1 if p.disposition == "attachment" else count_attachments(p.inner.root)
    return 1 if p.disposition == "attachment" or (p.filename and p.disposition != "inline") else 0


def render_part(p) -> bytes:
    return ("\n".join(p.head()) + "\n\n").encode("utf-8") + p.body()


class Msg:
    def __init__(self, slug: str, folder: str, headers: List[str], root, *, eol: str = "\n",
                 subject: str, sender: List[Tuple[str, str]], to: List[Tuple[str, str]],
                 cc: Optional[List[Tuple[str, str]]] = None, covers: List[str], mime_version: bool = True):
        self.slug, self.folder, self.headers, self.root, self.eol = slug, folder, headers, root, eol.encode()
        self.subject, self.sender, self.to, self.cc = subject, sender, to, cc or []
        self.covers, self.mime_version = covers, mime_version

    def render(self, eol: Optional[bytes] = None) -> bytes:
        eol = eol or self.eol
        head = list(self.headers) + (["MIME-Version: 1.0"] if self.mime_version else []) + self.root.head()
        data = ("\n".join(head) + "\n\n").encode("utf-8") + self.root.body()
        return data.replace(b"\n", eol) if eol != b"\n" else data

    def header(self, name: str) -> str:
        for line in self.headers:
            if line.lower().startswith(name.lower() + ":"):
                return line.split(":", 1)[1].strip()
        return ""

    def expect(self, n: int) -> Dict:
        lv = leaves(self.root)
        return {
            "id": f"{self.folder}/{n:02d}-{self.slug}",
            "folder": self.folder,
            "file": f"{self.folder}/{n:02d}-{self.slug}.eml",
            "covers": self.covers,
            "message_id": self.header("Message-ID"),
            "date": self.header("Date"),
            "subject": self.subject,
            "from": [list(a) for a in self.sender],
            "to": [list(a) for a in self.to],
            "cc": [list(a) for a in self.cc],
            "line_endings": "CRLF" if self.eol == b"\r\n" else "LF",
            "structure": tree(self.root),
            "attachments": count_attachments(self.root),
            "parts": [x.expect() for x in lv],
        }


def std(mid: str, date: str, frm: str, to: str, subject: str, extra: Optional[List[str]] = None) -> List[str]:
    return [f"Message-ID: <{mid}@mime-edge.example.com>", f"Date: {date}", f"From: {frm}", f"To: {to}",
            f"Subject: {subject}"] + (extra or [])


def ew(text: str, charset: str = "UTF-8", enc: str = "B") -> str:
    """One RFC 2047 encoded word."""
    data = text.encode(charset)
    if enc == "B":
        return f"=?{charset}?B?{base64.b64encode(data).decode()}?="
    q = "".join(chr(c) if (48 <= c <= 57 or 65 <= c <= 90 or 97 <= c <= 122) else ("_" if c == 32 else f"={c:02X}") for c in data)
    return f"=?{charset}?Q?{q}?="


def rfc2231(value: str, chunk: int = 30) -> List[str]:
    """filename*0*=UTF-8''..; filename*1*=.. continuation parameters (RFC 2231)."""
    enc = "".join(chr(c) if (48 <= c <= 57 or 65 <= c <= 90 or 97 <= c <= 122 or chr(c) in "-_.") else f"%{c:02X}"
                  for c in value.encode("utf-8"))
    pieces, i = [], 0
    while i < len(enc):
        j = min(i + chunk, len(enc))
        while "%" in enc[max(j - 2, i):j] and j < len(enc):  # don't split a %XX escape
            j += 1
        pieces.append(enc[i:j])
        i = j
    return [f"filename*{k}*={'UTF-8' + chr(39) * 2 if k == 0 else ''}{p}" for k, p in enumerate(pieces)]


ME = ("Avery Example", "avery@mime-edge.example.com")
ME_H = "Avery Example <avery@mime-edge.example.com>"

# ---------------------------------------------------------------- the messages

M: List[Msg] = []

# 01 UTF-8 8bit plain text, multilingual, Base64 encoded-word subject
t01 = ("Hallo Avery,\n\nGrüße aus Köln. Some text in other scripts:\n\n"
       "  Greek:    Καλημέρα κόσμε\n  Russian:  Привет, мир\n  Chinese:  你好，世界\n"
       "  Japanese: こんにちは世界\n  Arabic:   مرحبا بالعالم\n  Hebrew:   שלום עולם\n"
       "  Emoji:    👋🌍 (four-byte UTF-8)\n\nBis bald,\nJörg\n")
s01 = "Grüße aus Köln – Übersicht ✓"
M.append(Msg("utf8-8bit-plain", "inbox",
             std("01", "Mon, 02 Mar 2026 09:15:00 +0100", f"{ew('Jörg Müller')} <joerg@example.de>", ME_H, ew(s01)),
             Leaf("text/plain", t01.encode(), "8bit", charset="utf-8"),
             subject=s01, sender=[("Jörg Müller", "joerg@example.de")], to=[ME],
             covers=["utf-8 8bit body", "multiple scripts incl. RTL", "4-byte UTF-8", "RFC 2047 B subject and display name"]))

# 02 ISO-8859-1 quoted-printable with soft line breaks and '=' signs
t02 = ("Bonjour,\n\nLe menu de vendredi : café, crème brûlée, tarte à la rhubarbe et oeufs à la neige.\n"
       "Une très longue ligne pour forcer des retours à la ligne doux en quoted-printable, avec des accents : é è ê ë à â ç ô û ù ï.\n"
       "Prix : 12 EUR (l'euro n'existe pas en ISO-8859-1).\n2+2=4\n\nÀ bientôt,\nAmélie\n")
s02 = "Café crème brûlée"
M.append(Msg("latin1-quoted-printable", "inbox",
             std("02", "Tue, 03 Mar 2026 12:00:00 +0100", f"{ew('Amélie Durand', 'ISO-8859-1', 'Q')} <amelie@example.fr>",
                 ME_H, ew(s02, "ISO-8859-1", "Q")),
             Leaf("text/plain", t02.encode("iso-8859-1"), "quoted-printable", charset="iso-8859-1"),
             eol="\r\n", subject=s02, sender=[("Amélie Durand", "amelie@example.fr")], to=[ME],
             covers=["ISO-8859-1", "quoted-printable soft line breaks and =3D", "RFC 2047 Q subject", "CRLF"]))

# 03 windows-1252 8bit: smart quotes, euro sign, en dash (bytes 0x80-0x9F)
t03 = "Hi Avery,\n\n“Smart quotes”, ‘single ones’, an en dash – an em dash — and €42.50 for the ticket…\n\nCheers,\nSam\n"
M.append(Msg("windows-1252-8bit", "inbox",
             std("03", "Wed, 04 Mar 2026 16:45:00 -0500", "Sam Rivera <sam@example.com>", ME_H, "Ticket price"),
             Leaf("text/plain", t03.encode("cp1252"), "8bit", charset="windows-1252"),
             eol="\r\n", subject="Ticket price", sender=[("Sam Rivera", "sam@example.com")], to=[ME],
             covers=["windows-1252 (bytes 0x80-0x9F)", "8bit", "CRLF"]))

# 04 ISO-2022-JP, 7bit with escape sequences
t04 = "アヴェリーさん\n\n来週の会議は火曜日の午後二時からです。\n資料は後ほど送ります。\n\n田中\n"
s04 = "会議の日程について"
M.append(Msg("iso-2022-jp", "inbox",
             std("04", "Thu, 05 Mar 2026 10:30:00 +0900", f"{ew('田中 花子', 'ISO-2022-JP')} <hanako@example.jp>",
                 ME_H, ew(s04, "ISO-2022-JP")),
             Leaf("text/plain", t04.encode("iso2022_jp"), "7bit", charset="ISO-2022-JP"),
             eol="\r\n", subject=s04, sender=[("田中 花子", "hanako@example.jp")], to=[ME],
             covers=["ISO-2022-JP (stateful 7bit)", "RFC 2047 B in ISO-2022-JP"]))

# 05 KOI8-R base64, mixed-case CTE label and quoted upper-case charset
t05 = "Здравствуйте, Эйвери!\n\nОтчёт за квартал готов. Посмотрите, пожалуйста, до пятницы.\n\nС уважением,\nИван\n"
M.append(Msg("koi8r-base64", "inbox",
             std("05", "Fri, 06 Mar 2026 08:05:00 +0300", "Ivan Petrov <ivan@example.ru>", ME_H, ew("Отчёт за квартал", "KOI8-R")),
             Leaf("text/plain", t05.encode("koi8_r"), "base64", headers=['Content-Type: text/plain; charset="KOI8-R"',
                                                                         "Content-Transfer-Encoding: Base64"], charset='"KOI8-R"'),
             subject="Отчёт за квартал", sender=[("Ivan Petrov", "ivan@example.ru")], to=[ME],
             covers=["KOI8-R", "base64 text", "CTE label in mixed case", "quoted upper-case charset"]))

# 06 multipart/alternative text + HTML, both QP UTF-8
p06 = "Hi Avery,\n\nThe launch is on Thursday. Agenda:\n\n* Demo\n* Q&A\n\nNaïve café test: ✓\n"
h06 = ("<!DOCTYPE html>\n<html><body>\n<p>Hi Avery,</p>\n<p>The launch is on <b>Thursday</b>. Agenda:</p>\n"
       "<ul><li>Demo</li><li>Q&amp;A</li></ul>\n<p style=\"color:#336699;font-family:Arial,sans-serif\">Naïve café test: ✓</p>\n</body></html>\n")
M.append(Msg("alternative-text-html", "inbox",
             std("06", "Mon, 09 Mar 2026 14:00:00 +0000", "Launch Team <launch@example.com>", ME_H, "Launch agenda"),
             Multi("multipart/alternative", "=_alt_06_example", [
                 Leaf("text/plain", p06.encode(), "quoted-printable", charset="utf-8"),
                 Leaf("text/html", h06.encode(), "quoted-printable", charset="utf-8")]),
             eol="\r\n", subject="Launch agenda", sender=[("Launch Team", "launch@example.com")], to=[ME],
             covers=["multipart/alternative", "HTML", "quoted-printable UTF-8 with =3D in attributes", "boundary starting with ="]))

# 07 HTML only, base64
h07 = ("<html><head><meta charset=\"utf-8\"><title>Newsletter</title></head>\n<body><h1>March newsletter</h1>\n"
       "<p>No plain-text alternative in this one. Ünïcödé héadline → ok.</p>\n<table border=\"1\"><tr><td>A</td><td>B</td></tr></table>\n"
       "</body></html>\n")
M.append(Msg("html-only-base64", "inbox",
             std("07", "Tue, 10 Mar 2026 07:00:00 +0000", "News <news@example.org>", ME_H, "March newsletter"),
             Leaf("text/html", h07.encode(), "base64", charset="utf-8"),
             subject="March newsletter", sender=[("News", "news@example.org")], to=[ME],
             covers=["HTML only, no text/plain", "base64 HTML"]))

# 08 multipart/mixed with a PDF attachment, filename with a space
M.append(Msg("mixed-pdf-attachment", "inbox",
             std("08", "Wed, 11 Mar 2026 11:11:00 -0800", "Priya Shah <priya@example.com>", ME_H, "Q3 report attached"),
             Multi("multipart/mixed", "----=_Part_08_1234567890", [
                 Leaf("text/plain", b"Hi Avery,\n\nQ3 report attached.\n\nPriya\n", "7bit", charset="us-ascii"),
                 Leaf("application/pdf", PDF_Q3, "base64", disposition="attachment", filename="Q3 report.pdf")],
                 preamble=b"This is a multi-part message in MIME format.\n"),
             eol="\r\n", subject="Q3 report attached", sender=[("Priya Shah", "priya@example.com")], to=[ME],
             covers=["multipart/mixed", "PDF attachment", "filename with space", "preamble"]))

# 09 several attachments: PNG, CSV with BOM, ZIP, zero-byte file
csv09 = "﻿name,city,amount\nJörg,Köln,12.50\nAmélie,Paris,7.00\n山田,東京,1000\n"
M.append(Msg("mixed-many-attachments", "inbox",
             std("09", "Thu, 12 Mar 2026 17:20:00 +0000", "Sam Rivera <sam@example.com>", ME_H, "Files for the audit"),
             Multi("multipart/mixed", "b09", [
                 Leaf("text/plain", b"Four files: an image, a CSV, a zip and an empty file.\n", "7bit", charset="us-ascii"),
                 Leaf("image/png", PNG, "base64", disposition="attachment", filename="checker.png"),
                 Leaf("text/csv", csv09.encode("utf-8"), "base64", charset="utf-8", disposition="attachment", filename="ledger.csv"),
                 Leaf("application/zip", ZIP, "base64", disposition="attachment", filename="notes.zip"),
                 Leaf("text/plain", b"", "7bit", charset="us-ascii", disposition="attachment", filename="empty.txt")]),
             eol="\r\n", subject="Files for the audit", sender=[("Sam Rivera", "sam@example.com")], to=[ME],
             covers=["4 attachments", "image/png", "text/csv attachment with UTF-8 BOM", "application/zip", "zero-byte attachment", "unquoted short boundary"]))
M[-1].root.quote = False

# 10 nested: mixed[alternative[plain, related[html, inline png]], pdf]
h10 = ("<html><body><p>Logo below:</p><p><img src=\"cid:logo.0310@mime-edge.example.com\" alt=\"logo\"></p>"
       "<p>Report attached.</p></body></html>\n")
M.append(Msg("nested-related-inline-image", "inbox",
             std("10", "Fri, 13 Mar 2026 09:00:00 +0000", "Priya Shah <priya@example.com>", ME_H, "Report with logo"),
             Multi("multipart/mixed", "=_mixed_10", [
                 Multi("multipart/alternative", "=_alt_10", [
                     Leaf("text/plain", b"Logo below: [logo]\n\nReport attached.\n", "7bit", charset="us-ascii"),
                     Multi("multipart/related", "=_rel_10", [
                         Leaf("text/html", h10.encode(), "quoted-printable", charset="utf-8"),
                         Leaf("image/png", PNG, "base64", disposition="inline", filename="logo.png",
                              cid="logo.0310@mime-edge.example.com")], params='; type="text/html"')]),
                 Leaf("application/pdf", PDF_Q3, "base64", disposition="attachment", filename="report.pdf")],
                 preamble=b"This is a multi-part message in MIME format.\n"),
             eol="\r\n", subject="Report with logo", sender=[("Priya Shah", "priya@example.com")], to=[ME],
             covers=["three-level nesting", "multipart/related", "inline image referenced by cid:", "Content-ID"]))
M[-1].root.parts[0].parts[1].parts[1].headers = [
    'Content-Type: image/png; name="logo.png"', "Content-Transfer-Encoding: base64",
    'Content-Disposition: inline; filename="logo.png"', "Content-ID: <logo.0310@mime-edge.example.com>"]

# 11 RFC 2231 encoded and continued filename
fn11 = "Präsentation 2026 – Entwurf (final).pdf"
M.append(Msg("rfc2231-filename", "inbox",
             std("11", "Mon, 16 Mar 2026 13:37:00 +0100", f"{ew('Jörg Müller')} <joerg@example.de>", ME_H, ew("Präsentation")),
             Multi("multipart/mixed", "=_rfc2231_11", [
                 Leaf("text/plain", "Anbei die Präsentation.\n".encode(), "8bit", charset="utf-8"),
                 Leaf("application/pdf", PDF_DECK, "base64", disposition="attachment", filename=fn11,
                      headers=["Content-Type: application/pdf", "Content-Transfer-Encoding: base64",
                               "Content-Disposition: attachment;\n " + ";\n ".join(rfc2231(fn11))])]),
             subject="Präsentation", sender=[("Jörg Müller", "joerg@example.de")], to=[ME],
             covers=["RFC 2231 charset-encoded filename", "RFC 2231 continuations (filename*0*, filename*1*, ...)", "a UTF-8 character split across two continuations (legal: decode after joining)", "folded Content-Disposition"]))

# 12 RFC 2047 encoded filename (common in Outlook/Thunderbird output, not standard) + name= only
fn12 = "Résumé Zoë.txt"
M.append(Msg("rfc2047-filename-and-name-only", "inbox",
             std("12", "Tue, 17 Mar 2026 15:00:00 +0000", f"{ew('Zoë Martin', 'UTF-8', 'Q')} <zoe@example.com>", ME_H, "CV"),
             Multi("multipart/mixed", "=_rfc2047_12", [
                 Leaf("text/plain", b"My CV and a note are attached.\n", "7bit", charset="us-ascii"),
                 Leaf("text/plain", "Zoë Martin\nExperience: example only.\n".encode(), "base64", charset="utf-8",
                      disposition="attachment", filename=fn12,
                      headers=[f'Content-Type: text/plain; charset=utf-8; name="{ew(fn12)}"', "Content-Transfer-Encoding: base64",
                               f'Content-Disposition: attachment; filename="{ew(fn12)}"']),
                 Leaf("application/octet-stream", b"\x00\x01\x02\x03binary\xff\xfe", "base64", filename="data.bin",
                      headers=['Content-Type: application/octet-stream; name="data.bin"', "Content-Transfer-Encoding: base64"])]),
             eol="\r\n", subject="CV", sender=[("Zoë Martin", "zoe@example.com")], to=[ME],
             covers=["RFC 2047 encoded-word in quoted filename (non-standard, common)", "attachment named only by Content-Type name=", "no Content-Disposition"]))

# 13 forwarded message as message/rfc822 attachment
inner13 = Msg("inner", "-", std("13-inner", "Fri, 27 Feb 2026 18:00:00 +0100", f"{ew('Jörg Müller')} <joerg@example.de>",
                                 "Priya Shah <priya@example.com>", ew("Ursprüngliche Nachricht – Budget")),
              Multi("multipart/alternative", "=_inner_13", [
                  Leaf("text/plain", "Budget für April: 4.200 €\n".encode(), "quoted-printable", charset="utf-8"),
                  Leaf("text/html", "<p>Budget für April: <b>4.200 €</b></p>\n".encode(), "quoted-printable", charset="utf-8")]),
              subject="", sender=[], to=[], covers=[])
M.append(Msg("forward-as-attachment", "inbox",
             std("13", "Mon, 02 Mar 2026 08:00:00 +0000", "Priya Shah <priya@example.com>", ME_H, "Fwd: budget"),
             Multi("multipart/mixed", "=_fwd_13", [
                 Leaf("text/plain", b"See the original below, attached as a message.\n", "7bit", charset="us-ascii"),
                 Rfc822(inner13, disposition="attachment", filename="Budget.eml")]),
             eol="\r\n", subject="Fwd: budget", sender=[("Priya Shah", "priya@example.com")], to=[ME],
             covers=["message/rfc822 attachment", "multipart inside the attached message", "non-ASCII headers in the attached message"]))

# 14 calendar invite
ics14 = ("BEGIN:VCALENDAR\nPRODID:-//mime-edge corpus//EN\nVERSION:2.0\nMETHOD:REQUEST\nBEGIN:VEVENT\n"
         "UID:invite-14@mime-edge.example.com\nDTSTAMP:20260318T090000Z\nDTSTART:20260325T150000Z\n"
         "DTEND:20260325T153000Z\nSUMMARY:Design review\nORGANIZER;CN=Priya Shah:mailto:priya@example.com\n"
         "ATTENDEE;CN=Avery Example;RSVP=TRUE:mailto:avery@mime-edge.example.com\nEND:VEVENT\nEND:VCALENDAR\n")
M.append(Msg("calendar-invite", "inbox",
             std("14", "Wed, 18 Mar 2026 09:00:00 +0000", "Priya Shah <priya@example.com>", ME_H, "Invitation: Design review"),
             Multi("multipart/alternative", "=_cal_14", [
                 Leaf("text/plain", b"Design review, 25 March 2026 15:00-15:30 UTC.\n", "7bit", charset="us-ascii"),
                 Leaf("text/calendar", ics14.encode(), "7bit", charset="utf-8",
                      headers=['Content-Type: text/calendar; charset=utf-8; method=REQUEST', "Content-Transfer-Encoding: 7bit"])]),
             eol="\r\n", subject="Invitation: Design review", sender=[("Priya Shah", "priya@example.com")], to=[ME],
             covers=["text/calendar method=REQUEST", "iCalendar CRLF lines"]))

# 15 odd boundary characters, preamble, epilogue, body line that looks like a boundary
M.append(Msg("odd-boundary-preamble-epilogue", "inbox",
             std("15", "Thu, 19 Mar 2026 10:00:00 +0000", "Lint Bot <bot@example.net>", ME_H, "Boundary torture test"),
             Multi("multipart/mixed", "'()+_,-./:=? odd boundary", [
                 Leaf("text/plain", b"This line is not a boundary:\n--'()+_,-./:=? odd boundar\n--something-else\n", "7bit", charset="us-ascii"),
                 Leaf("text/plain", b"Second part.\n", "7bit", charset="us-ascii")],
                 preamble=b"Preamble text that MIME readers must ignore.\n",
                 epilogue=b"Epilogue text that MIME readers must ignore.\n"),
             subject="Boundary torture test", sender=[("Lint Bot", "bot@example.net")], to=[ME],
             covers=["boundary with every special character RFC 2046 allows, incl. space", "preamble and epilogue", "near-boundary lines in a body"]))

# 16 address and encoded-word edge cases
s16 = "Résumé review — naïve façade test"
M.append(Msg("address-and-encoded-word-edges", "inbox",
             ["Message-ID: <16@mime-edge.example.com>", "Date: Fri, 20 Mar 2026 11:00:00 +0000",
              f"From: {ew('José María', 'UTF-8', 'Q')} <jose@example.es>",
              f'To: "Doe, Jane" <jane@example.com>, {ew("Zoë")} <zoe@example.com>, avery@mime-edge.example.com',
              "Cc: Review Team: priya@example.com, Sam Rivera <sam@example.com>;",
              f"Subject: {ew('Résumé review — ')}\n {ew('naïve', 'ISO-8859-1', 'Q')} {ew(' façade test', 'UTF-8', 'Q')}"],
             Leaf("text/plain", b"Header edge cases only; the body is plain ASCII.\n", "7bit", charset="us-ascii"),
             subject=s16, sender=[("José María", "jose@example.es")],
             to=[("Doe, Jane", "jane@example.com"), ("Zoë", "zoe@example.com"), ("", "avery@mime-edge.example.com")],
             cc=[("", "priya@example.com"), ("Sam Rivera", "sam@example.com")],
             covers=["quoted display name with comma", "bare address", "group syntax in Cc", "folded subject",
                     "adjacent encoded words in two charsets (whitespace between them is dropped)", "space inside an encoded word"]))

# 17 RFC 6532 raw UTF-8 headers
M.append(Msg("raw-utf8-headers-rfc6532", "inbox",
             ["Message-ID: <17@mime-edge.example.com>", "Date: Mon, 23 Mar 2026 09:30:00 +0000",
              "From: Søren Kierkegård <soren@example.dk>", f"To: {ME_H}", "Subject: Smørrebrød på fredag 🥪"],
             Leaf("text/plain", "Raw UTF-8 in the headers, no encoded words (SMTPUTF8 style).\n".encode(), "8bit", charset="utf-8"),
             subject="Smørrebrød på fredag 🥪", sender=[("Søren Kierkegård", "soren@example.dk")], to=[ME],
             covers=["RFC 6532 raw UTF-8 Subject and From", "no RFC 2047 encoding"]))

# 18 format=flowed delsp=yes
f18 = ("This paragraph is sent as format=flowed with delsp=yes, so each line that ends in a \n"
       "space continues on the next line, and the space before the line break is \n"
       "deleted when the text is reflowed.\n\n> A quoted flowed line that also \n> continues.\n\n-- \nSig after the usenet signature separator\n")
M.append(Msg("format-flowed-delsp", "inbox",
             std("18", "Tue, 24 Mar 2026 10:10:00 +0000", "Flow Tester <flow@example.org>", ME_H, "Flowed text"),
             Leaf("text/plain", f18.encode(), "7bit", charset="us-ascii",
                  headers=["Content-Type: text/plain; charset=us-ascii; format=flowed; delsp=yes", "Content-Transfer-Encoding: 7bit"]),
             eol="\r\n", subject="Flowed text", sender=[("Flow Tester", "flow@example.org")], to=[ME],
             covers=["format=flowed delsp=yes (RFC 3676)", "trailing spaces that must survive", "signature separator '-- '"]))

# 19 emoji subject and base64 UTF-8 body
s19 = "🎉 Party on Friday 🍕🎂"
M.append(Msg("emoji-subject-base64-body", "inbox",
             std("19", "Wed, 25 Mar 2026 16:00:00 -0700", "Office Fun <fun@example.com>", ME_H, ew(s19)),
             Leaf("text/plain", "Pizza 🍕, cake 🎂 and a few flags 🇩🇪🇯🇵 (regional indicator pairs).\n".encode(), "base64", charset="utf-8"),
             subject=s19, sender=[("Office Fun", "fun@example.com")], to=[ME],
             covers=["emoji in subject", "regional-indicator flag pairs", "base64 UTF-8 text"]))

# 20 attachment as the whole message, no text part
M.append(Msg("single-part-attachment", "inbox",
             std("20", "Thu, 26 Mar 2026 06:00:00 +0000", "Scanner <scanner@example.com>", ME_H, "Scan 4471"),
             Leaf("application/pdf", PDF_SCAN, "base64", disposition="attachment", filename="scan-4471.pdf"),
             eol="\r\n", subject="Scan 4471", sender=[("Scanner", "scanner@example.com")], to=[ME],
             covers=["non-multipart message whose only part is an attachment"]))

# 21 empty body
M.append(Msg("empty-body", "inbox",
             std("21", "Fri, 27 Mar 2026 12:00:00 +0000", "Sam Rivera <sam@example.com>", ME_H, "(subject only, no body)"),
             Leaf("text/plain", b"", "7bit", charset="us-ascii"),
             subject="(subject only, no body)", sender=[("Sam Rivera", "sam@example.com")], to=[ME],
             covers=["zero-length body"]))

# 22 delivery status notification
dsn22 = ("Reporting-MTA: dns; mx.mime-edge.example.com\nArrival-Date: Mon, 30 Mar 2026 08:59:58 +0000\n\n"
         "Final-Recipient: rfc822; nobody@example.net\nAction: failed\nStatus: 5.1.1\n"
         "Diagnostic-Code: smtp; 550 5.1.1 <nobody@example.net>: Recipient address rejected\n")
hdr22 = ("Message-ID: <22-orig@mime-edge.example.com>\nDate: Mon, 30 Mar 2026 08:59:50 +0000\n"
         f"From: {ME_H}\nTo: nobody@example.net\nSubject: Hello?\n")
M.append(Msg("delivery-status-bounce", "inbox",
             std("22", "Mon, 30 Mar 2026 09:00:00 +0000", "Mail Delivery System <MAILER-DAEMON@mime-edge.example.com>",
                 ME_H, "Undelivered Mail Returned to Sender", ["Auto-Submitted: auto-replied"]),
             Multi("multipart/report", "=_dsn_22", [
                 Leaf("text/plain", b"Your message could not be delivered to nobody@example.net.\n", "7bit", charset="us-ascii"),
                 Leaf("message/delivery-status", dsn22.encode(), "7bit", headers=["Content-Type: message/delivery-status"]),
                 Leaf("text/rfc822-headers", hdr22.encode(), "7bit", headers=["Content-Type: text/rfc822-headers"])],
                 params="; report-type=delivery-status"),
             eol="\r\n", subject="Undelivered Mail Returned to Sender",
             sender=[("Mail Delivery System", "MAILER-DAEMON@mime-edge.example.com")], to=[ME],
             covers=["multipart/report (RFC 3464 bounce)", "message/delivery-status", "text/rfc822-headers"]))

# 23 8bit UTF-8 body with no charset label
M.append(Msg("unlabelled-8bit", "inbox",
             std("23", "Tue, 31 Mar 2026 10:00:00 +0000", "Old Client <old@example.net>", ME_H, "No charset label"),
             Leaf("text/plain", "This body is UTF-8 (naïve, Grüße) but the Content-Type has no charset.\n".encode(), "8bit",
                  headers=["Content-Type: text/plain", "Content-Transfer-Encoding: 8bit"]),
             subject="No charset label", sender=[("Old Client", "old@example.net")], to=[ME],
             covers=["8bit text without a charset parameter (default us-ascii is wrong; readers must guess)"]))

# 24 Apple-Mail style text / inline image / text
M.append(Msg("inline-image-between-text", "inbox",
             std("24", "Wed, 01 Apr 2026 19:00:00 +0200", "Lea Novak <lea@example.si>", ME_H, "Photo"),
             Multi("multipart/mixed", "Apple-Mail=_24", [
                 Leaf("text/plain", b"Before the picture:\n", "7bit", charset="us-ascii"),
                 Leaf("image/png", PNG, "base64", disposition="inline", filename="IMG_0024.png",
                      headers=['Content-Type: image/png; name="IMG_0024.png"', "Content-Transfer-Encoding: base64",
                               'Content-Disposition: inline; filename="IMG_0024.png"']),
                 Leaf("text/plain", b"\nAnd after it.\n", "7bit", charset="us-ascii")]),
             eol="\r\n", subject="Photo", sender=[("Lea Novak", "lea@example.si")], to=[ME],
             covers=["inline image between two text parts", "Content-Disposition: inline with filename"]))

# 25 sent: base64 UTF-8 body + attachment, Bcc kept in a sent copy
M.append(Msg("sent-with-attachment-bcc", "sent",
             std("25", "Thu, 02 Apr 2026 10:00:00 +0000", ME_H, "Priya Shah <priya@example.com>", "Re: Q3 report attached",
                 ["Bcc: Sam Rivera <sam@example.com>", "In-Reply-To: <08@mime-edge.example.com>",
                  "References: <08@mime-edge.example.com>"]),
             Multi("multipart/mixed", "=_sent_25", [
                 Leaf("text/plain", "Thanks Priya — comments attached. Ça marche.\n".encode(), "base64", charset="utf-8"),
                 Leaf("text/csv", b"page,comment\n2,typo\n5,check total\n", "7bit", charset="us-ascii",
                      disposition="attachment", filename="comments.csv")]),
             subject="Re: Q3 report attached", sender=[ME], to=[("Priya Shah", "priya@example.com")],
             covers=["sent copy with Bcc header", "In-Reply-To/References threading", "base64 UTF-8 text"]))

# 26 sent: HTML reply quoting the original
h26 = ("<html><body><p>Sounds good, see you Thursday.</p>\n<blockquote type=\"cite\" style=\"border-left:2px solid #ccc;padding-left:8px\">\n"
       "<p>Hi Avery,</p><p>The launch is on <b>Thursday</b>.</p></blockquote>\n</body></html>\n")
M.append(Msg("sent-html-reply-quoted", "sent",
             std("26", "Mon, 09 Mar 2026 15:00:00 +0000", ME_H, "Launch Team <launch@example.com>", "Re: Launch agenda",
                 ["In-Reply-To: <06@mime-edge.example.com>"]),
             Multi("multipart/alternative", "=_alt_26", [
                 Leaf("text/plain", b"Sounds good, see you Thursday.\n\n> Hi Avery,\n> The launch is on Thursday.\n", "7bit", charset="us-ascii"),
                 Leaf("text/html", h26.encode(), "quoted-printable", charset="utf-8")]),
             eol="\r\n", subject="Re: Launch agenda", sender=[ME], to=[("Launch Team", "launch@example.com")],
             covers=["HTML reply with blockquote", "quoted plain-text reply"]))


def main() -> None:
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    expected = []
    for n, m in enumerate(M, 1):
        e = m.expect(n)
        path = os.path.join(OUT, *e["file"].split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(m.render())
        expected.append(e)
    with open(os.path.join(HERE, "expected.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(expected, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"Wrote {len(M)} messages to {OUT}")


if __name__ == "__main__":
    main()
