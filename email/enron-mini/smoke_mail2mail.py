#!/usr/bin/env python3
"""smoke_mail2mail.py — convert every corpus format with mail2mail (eml) and compare with manifest.json."""
import collections, json, os, subprocess, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_corpus
from build_corpus import body_sha256

ROOT = os.path.dirname(os.path.abspath(__file__))
M2M = sys.argv[1]
man = json.load(open(os.path.join(ROOT, "manifest.json")))
allh = collections.Counter(m["body_sha256"] for m in man["messages"])
def sub(prefix):
    return collections.Counter(m["body_sha256"] for m in man["messages"] if m["id"].startswith(prefix))
F = os.path.join(ROOT, "formats")
WORK = tempfile.mkdtemp(prefix="corpus-smoke-")
src_of = lambda n: build_corpus.materialize(n, WORK) if n in build_corpus.ARCHIVED_FORMATS else os.path.join(F, n)
cases = [(n, src_of(n), allh) for n in ("cmu-original", "eml", "maildir", "mh", "mbox", "mmdf", "babyl", "gmail-takeout-style", "emlx-spec-built")]
C = os.path.join(F, "compressed")
cases += [(f"compressed/{f}", os.path.join(C, f), sub(p)) for f, p in (
    ("arnold-j-inbox.mbox.gz", "arnold-j/inbox/"), ("arnold-j-inbox.mbox.bz2", "arnold-j/inbox/"),
    ("arnold-j-inbox.mbox.xz", "arnold-j/inbox/"), ("allen-p-eml.zip", "allen-p/"),
    ("arora-h-maildir.tar.gz", "arora-h/"), ("allen-p-maildir.tar.gz", "allen-p/"), ("badeer-r-mbox.tar", "badeer-r/"))]
rows = []
for name, src, want in cases:
    with tempfile.TemporaryDirectory() as out:
        res = subprocess.run([sys.executable, os.path.join(M2M, "mail2mail.py"), "eml", src, out, "--no-progress",
                              "--no-eta-history", "--dedup", "none", "--include-deleted", "--allow-partial"],
                             capture_output=True, text=True, timeout=600)
        got = collections.Counter()
        for r, d, fs in os.walk(out):
            for f in fs:
                if f.endswith(".eml"):
                    got[body_sha256(open(os.path.join(r, f), "rb").read())] += 1
        missing = sum((want - got).values()); extra = sum((got - want).values())
        rows.append((name, sum(want.values()), sum(got.values()), missing, extra, res.returncode))
print(f"{'format':38} {'expected':>8} {'written':>8} {'missing':>8} {'changed/extra':>13} exit")
for r in rows:
    flag = "" if r[3] == r[4] == 0 else "  <--"
    print(f"{r[0]:38} {r[1]:8} {r[2]:8} {r[3]:8} {r[4]:13} {r[5]:4}{flag}")
