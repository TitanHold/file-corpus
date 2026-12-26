#!/usr/bin/env python3
"""smoke_mail2mail.py — convert every corpus format with mail2mail (eml) and compare with manifest.json."""
import collections, json, os, subprocess, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_corpus
from build_corpus import body_sha256

ROOT = os.path.dirname(os.path.abspath(__file__))
if len(sys.argv) < 2:
    sys.exit("Usage: smoke_mail2mail.py <path-to-mail2mail-repo>")
M2M = os.path.abspath(sys.argv[1])
M2M_SCRIPT = os.path.join(M2M, "mail2mail.py")
if not os.path.isfile(M2M_SCRIPT):
    sys.exit(f"mail2mail.py not found at {M2M_SCRIPT}")
with open(os.path.join(ROOT, "manifest.json"), encoding="utf-8") as mf:
    man = json.load(mf)
allh = collections.Counter(m["body_sha256"] for m in man["messages"])
def sub(prefix):
    return collections.Counter(m["body_sha256"] for m in man["messages"] if m["id"].startswith(prefix))
F = os.path.join(ROOT, "formats")
MAX_EML_BYTES = 64 * 1024 * 1024
rows = []
with tempfile.TemporaryDirectory(prefix="corpus-smoke-") as WORK:
    src_of = lambda n: build_corpus.materialize(n, WORK) if n in build_corpus.ARCHIVED_FORMATS else os.path.join(F, n)
    cases = [(n, src_of(n), allh) for n in ("cmu-original", "eml", "maildir", "mh", "mbox", "mmdf", "babyl", "gmail-takeout-style", "emlx-spec-built")]
    C = os.path.join(F, "compressed")
    cases += [(f"compressed/{f}", os.path.join(C, f), sub(p)) for f, p in (
        ("arnold-j-inbox.mbox.gz", "arnold-j/inbox/"), ("arnold-j-inbox.mbox.bz2", "arnold-j/inbox/"),
        ("arnold-j-inbox.mbox.xz", "arnold-j/inbox/"), ("allen-p-eml.zip", "allen-p/"),
        ("arora-h-maildir.tar.gz", "arora-h/"), ("allen-p-maildir.tar.gz", "allen-p/"), ("badeer-r-mbox.tar", "badeer-r/"))]
    for name, src, want in cases:
        with tempfile.TemporaryDirectory() as out:
            try:
                res = subprocess.run([sys.executable, M2M_SCRIPT, "eml", src, out, "--no-progress",
                                      "--no-eta-history", "--dedup", "none", "--include-deleted", "--allow-partial"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
                rc = res.returncode
            except subprocess.TimeoutExpired:
                rows.append((name, sum(want.values()), 0, sum(want.values()), 0, -1))
                continue
            got = collections.Counter()
            for r, d, fs in os.walk(out, followlinks=False):
                for f in fs:
                    if f.endswith(".eml"):
                        p = os.path.join(r, f)
                        if os.path.islink(p):
                            continue
                        with open(p, "rb") as ef:
                            raw = ef.read(MAX_EML_BYTES + 1)
                        if len(raw) > MAX_EML_BYTES:
                            raise RuntimeError(f"Output .eml exceeded {MAX_EML_BYTES} bytes: {p}")
                        got[body_sha256(raw)] += 1
            missing = sum((want - got).values()); extra = sum((got - want).values())
            rows.append((name, sum(want.values()), sum(got.values()), missing, extra, rc))
print(f"{'format':38} {'expected':>8} {'written':>8} {'missing':>8} {'changed/extra':>13} exit")
failed = False
for r in rows:
    row_bad = not (r[3] == r[4] == 0 and r[5] == 0)
    if row_bad:
        failed = True
    flag = "  <--" if row_bad else ""
    print(f"{r[0]:38} {r[1]:8} {r[2]:8} {r[3]:8} {r[4]:13} {r[5]:4}{flag}")
sys.exit(1 if failed else 0)
