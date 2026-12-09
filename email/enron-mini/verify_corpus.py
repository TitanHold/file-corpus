#!/usr/bin/env python3
"""verify_corpus.py — read every format back with the standard library and check it against manifest.json."""
import gzip, bz2, lzma, io, json, mailbox, os, re, sys, tarfile, tempfile, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_corpus
from build_corpus import body_sha256

ROOT = os.path.dirname(os.path.abspath(__file__))
F = os.path.join(ROOT, "formats")
man = json.load(open(os.path.join(ROOT, "manifest.json")))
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

def walk_files(base, ext=None):
    for r, d, fs in os.walk(base):
        d.sort()
        for n in sorted(fs):
            if ext is None or n.endswith(ext):
                yield os.path.join(r, n)

WORK = tempfile.mkdtemp(prefix="corpus-verify-")


def read_format(name):
    base = build_corpus.materialize(name, WORK) if name in build_corpus.ARCHIVED_FORMATS else os.path.join(F, name)
    if name in ("eml", "cmu-original"):
        return [open(p, "rb").read() for p in walk_files(base)]
    if name == "maildir":
        out = []
        for c in sorted(os.listdir(base)):
            md = mailbox.Maildir(os.path.join(base, c), factory=None, create=False)
            for b in [md] + [md.get_folder(x) for x in md.list_folders()]:
                out += [b.get_bytes(k) for k in b.keys()]
        return out
    if name == "mh":
        out = []
        def rec(box):
            for k in box.keys(): out.append(box.get_bytes(k))
            for sub in box.list_folders(): rec(box.get_folder(sub))
        for c in sorted(os.listdir(base)): rec(mailbox.MH(os.path.join(base, c), create=False))
        return out
    cls = {"mbox": mailbox.mbox, "mmdf": mailbox.MMDF, "babyl": mailbox.Babyl, "gmail-takeout-style": mailbox.mbox}[name]
    ext = {"mbox": ".mbox", "mmdf": ".mmdf", "babyl": ".babyl", "gmail-takeout-style": ".mbox"}[name]
    out = []
    for p in walk_files(base, ext):
        b = cls(p, create=False)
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
for name in ("cmu-original", "eml", "maildir", "mh", "mmdf", "babyl"):
    check(name, read_format(name), all_hashes)
check("mbox (one >From level unescaped)", read_format("mbox"), all_hashes, unescape=True)
check("gmail-takeout-style", [strip_gmail_headers(r) for r in read_format("gmail-takeout-style")], all_hashes, unescape=True)

emlx = []
for p in walk_files(os.path.join(F, "emlx-spec-built"), ".emlx"):
    data = open(p, "rb").read()
    n, rest = data.split(b"\n", 1)
    emlx.append(rest[: int(n)])
check("emlx-spec-built (length-prefixed)", emlx, all_hashes)

sub = lambda prefix: [m["body_sha256"] for m in man["messages"] if m["id"].startswith(prefix)]
C = os.path.join(F, "compressed")
for ext, opener in ((".gz", gzip.decompress), (".bz2", bz2.decompress), (".xz", lzma.decompress)):
    data = opener(open(os.path.join(C, "arnold-j-inbox.mbox" + ext), "rb").read())
    with tempfile.NamedTemporaryFile(suffix=".mbox") as t:
        t.write(data); t.flush()
        box = mailbox.mbox(t.name, create=False)
        check(f"compressed/arnold-j-inbox.mbox{ext}", [box.get_bytes(k) for k in box.keys()], sub("arnold-j/inbox/"), unescape=True)
with zipfile.ZipFile(os.path.join(C, "allen-p-eml.zip")) as z:
    check("compressed/allen-p-eml.zip", [z.read(n) for n in z.namelist()], sub("allen-p/"))
with tempfile.TemporaryDirectory() as td:
    with tarfile.open(os.path.join(C, "arora-h-maildir.tar.gz")) as t: t.extractall(td, filter="data")
    md = mailbox.Maildir(os.path.join(td, "arora-h"), factory=None, create=False)
    check("compressed/arora-h-maildir.tar.gz", [b.get_bytes(k) for b in [md] + [md.get_folder(x) for x in md.list_folders()] for k in b.keys()], sub("arora-h/"))
with tempfile.TemporaryDirectory() as td:
    with tarfile.open(os.path.join(C, "badeer-r-mbox.tar")) as t: t.extractall(td, filter="data")
    raws = []
    for p in walk_files(td, ".mbox"):
        b = mailbox.mbox(p, create=False); raws += [b.get_bytes(k) for k in b.keys()]
    check("compressed/badeer-r-mbox.tar", raws, sub("badeer-r/"), unescape=True)

with tempfile.TemporaryDirectory() as td:
    with tarfile.open(os.path.join(C, "allen-p-maildir.tar.gz")) as t: t.extractall(td, filter="data")
    md = mailbox.Maildir(os.path.join(td, "allen-p"), factory=None, create=False)
    check("compressed/allen-p-maildir.tar.gz", [b.get_bytes(k) for b in [md] + [md.get_folder(x) for x in md.list_folders()] for k in b.keys()], sub("allen-p/"))

# Structural check that does not rely on Python reading back what Python wrote: in Babyl, every
# message must have a header section before "*** EOOH ***"/its visible headers.
empty = sum(open(p, "rb").read().count(b"*** EOOH ***\n\n") for p in walk_files(os.path.join(F, "babyl"), ".babyl"))
print(f"{'OK ' if empty == 0 else 'BAD'} {'babyl: no empty header sections':42} {empty:5} empty")
ok &= empty == 0

print("ALL OK" if ok else "MISMATCHES FOUND")
sys.exit(0 if ok else 1)
