#!/usr/bin/env python3
"""verify_corpus.py — read every format back with the standard library and check it against manifest.json."""
import bz2, contextlib, gzip, json, lzma, mailbox, os, re, sys, tarfile, tempfile, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_corpus
from build_corpus import body_sha256

# Corpus mailbox files are committed LF-delimited (-text); match that on Windows where os.linesep is CRLF.
mailbox.linesep = b"\n"
if os.name == "nt":
    # Maildir archives are extracted with '!' replacing ':' to avoid NTFS Alternate Data Streams.
    mailbox.Maildir.colon = "!"

ROOT = os.path.dirname(os.path.abspath(__file__))
F = os.path.join(ROOT, "formats")
with open(os.path.join(ROOT, "manifest.json"), encoding="utf-8") as mf:
    man = json.load(mf)
by_hash = {}
for m in man["messages"]:
    by_hash.setdefault(m["body_sha256"], []).append(m)
FROM_ESC = re.compile(rb"^>From ", re.M)

def h(raw, unescape=False):
    if unescape:
        data = raw.replace(b"\r\n", b"\n")
        sep = data.find(b"\n\n")
        raw = data[:sep + 2] + FROM_ESC.sub(b"From ", data[sep + 2:])
    return body_sha256(raw)

def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()

def walk_files(base, ext=None):
    for r, d, fs in os.walk(base):
        d.sort()
        for n in sorted(fs):
            if ext is None or n.endswith(ext):
                yield os.path.join(r, n)

def read_maildir(path):
    out = []
    with contextlib.closing(mailbox.Maildir(path, factory=None, create=False)) as md:
        out += [md.get_bytes(k) for k in md.keys()]
        for sub in md.list_folders():
            with contextlib.closing(md.get_folder(sub)) as box:
                out += [box.get_bytes(k) for k in box.keys()]
    return out

def read_format(name, workdir):
    base = build_corpus.materialize(name, workdir) if name in build_corpus.ARCHIVED_FORMATS else os.path.join(F, name)
    if name in ("eml", "cmu-original"):
        return [read_bytes(p) for p in walk_files(base)]
    if name == "maildir":
        out = []
        for c in sorted(os.listdir(base)):
            out += read_maildir(os.path.join(base, c))
        return out
    if name == "mh":
        out = []
        def rec(box):
            with contextlib.closing(box):
                for k in box.keys(): out.append(box.get_bytes(k))
                for sub in box.list_folders(): rec(box.get_folder(sub))
        for c in sorted(os.listdir(base)): rec(mailbox.MH(os.path.join(base, c), create=False))
        return out
    cls = {"mbox": mailbox.mbox, "mmdf": mailbox.MMDF, "babyl": mailbox.Babyl, "gmail-takeout-style": mailbox.mbox}[name]
    ext = {"mbox": ".mbox", "mmdf": ".mmdf", "babyl": ".babyl", "gmail-takeout-style": ".mbox"}[name]
    out = []
    for p in walk_files(base, ext):
        with contextlib.closing(cls(p, create=False)) as b:
            out += [b.get_bytes(k) for k in b.keys()]
    return out

def strip_gmail_headers(raw):
    lines = raw.split(b"\n")
    while lines and (lines[0].startswith(b"X-GM-THRID:") or lines[0].startswith(b"X-Gmail-Labels:")):
        lines.pop(0)
    return b"\n".join(lines)

ok = True
def check(label, raws, expected, unescape=False):
    global ok
    got = sorted(h(r, unescape) for r in raws)
    want = sorted(expected)
    status = "OK " if got == want else "BAD"
    ok &= got == want
    print(f"{status} {label:42} {len(raws):5} messages (expected {len(want)})")

all_hashes = [m["body_sha256"] for m in man["messages"]]
with tempfile.TemporaryDirectory(prefix="corpus-verify-") as WORK:
    for name in ("cmu-original", "eml", "maildir", "mh", "mmdf", "babyl"):
        check(name, read_format(name, WORK), all_hashes)
    check("mbox (one >From level unescaped)", read_format("mbox", WORK), all_hashes, unescape=True)
    check("gmail-takeout-style", [strip_gmail_headers(r) for r in read_format("gmail-takeout-style", WORK)], all_hashes, unescape=True)

    emlx = []
    for p in walk_files(os.path.join(F, "emlx-spec-built"), ".emlx"):
        data = read_bytes(p)
        n, rest = data.split(b"\n", 1)
        emlx.append(rest[: int(n)])
    check("emlx-spec-built (length-prefixed)", emlx, all_hashes)

    sub = lambda prefix: [m["body_sha256"] for m in man["messages"] if m["id"].startswith(prefix)]
    C = os.path.join(F, "compressed")
    for ext, opener in ((".gz", gzip.decompress), (".bz2", bz2.decompress), (".xz", lzma.decompress)):
        data = opener(read_bytes(os.path.join(C, "arnold-j-inbox.mbox" + ext)))
        with tempfile.TemporaryDirectory() as td:
            mbox_path = os.path.join(td, "arnold-j-inbox.mbox")
            with open(mbox_path, "wb") as t:
                t.write(data)
            with contextlib.closing(mailbox.mbox(mbox_path, create=False)) as box:
                check(f"compressed/arnold-j-inbox.mbox{ext}", [box.get_bytes(k) for k in box.keys()], sub("arnold-j/inbox/"), unescape=True)
    with zipfile.ZipFile(os.path.join(C, "allen-p-eml.zip")) as z:
        check("compressed/allen-p-eml.zip", [z.read(n) for n in z.namelist()], sub("allen-p/"))
    with tempfile.TemporaryDirectory() as td:
        build_corpus.extract_tar(os.path.join(C, "arora-h-maildir.tar.gz"), td)
        check("compressed/arora-h-maildir.tar.gz", read_maildir(os.path.join(td, "arora-h")), sub("arora-h/"))
    with tempfile.TemporaryDirectory() as td:
        with tarfile.open(os.path.join(C, "badeer-r-mbox.tar")) as t: t.extractall(td, filter="data")
        raws = []
        for p in walk_files(td, ".mbox"):
            with contextlib.closing(mailbox.mbox(p, create=False)) as b:
                raws += [b.get_bytes(k) for k in b.keys()]
        check("compressed/badeer-r-mbox.tar", raws, sub("badeer-r/"), unescape=True)

    with tempfile.TemporaryDirectory() as td:
        build_corpus.extract_tar(os.path.join(C, "allen-p-maildir.tar.gz"), td)
        check("compressed/allen-p-maildir.tar.gz", read_maildir(os.path.join(td, "allen-p")), sub("allen-p/"))

    # Structural check that does not rely on Python reading back what Python wrote: in Babyl, every
    # message must have a header section before "*** EOOH ***"/its visible headers.
    empty = sum(read_bytes(p).count(b"*** EOOH ***\n\n") for p in walk_files(os.path.join(F, "babyl"), ".babyl"))
    print(f"{'OK ' if empty == 0 else 'BAD'} {'babyl: no empty header sections':42} {empty:5} empty")
    ok &= empty == 0

print("ALL OK" if ok else "MISMATCHES FOUND")
sys.exit(0 if ok else 1)
