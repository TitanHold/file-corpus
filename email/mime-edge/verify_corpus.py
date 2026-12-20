#!/usr/bin/env python3
"""verify_corpus.py — read every format back with the standard library and check each message's
bytes and MIME structure against manifest.json (the intended content, not a parser's view)."""
import collections, contextlib, email, hashlib, json, mailbox, os, re, sys, tempfile
from email import policy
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
by_mid = {m["message_id"]: m for m in man["messages"]}
FROM_ESC = re.compile(rb"^>From ", re.M)
quirks = collections.Counter()


def normalise(ctype, data):
    if ctype.split("/")[0] == "text":
        data = data.replace(b"\r\n", b"\n").rstrip(b"\n")
    return data


def unsurrogate(s):
    """Python quirk: with message_from_bytes, raw UTF-8 (RFC 6532) in an address header's display
    name comes back as surrogate escapes in .addresses, although str(header) decodes it."""
    try:
        s.encode("utf-8")
        return s
    except UnicodeEncodeError:
        quirks["raw UTF-8 display name returned as surrogates by .addresses"] += 1
        return s.encode("utf-8", "surrogateescape").decode("utf-8")


def leaves(p):
    ct = p.get_content_type()
    if ct == "message/rfc822":
        return leaves(p.get_payload()[0])
    if ct == "message/delivery-status":
        return [p]
    if p.is_multipart():
        return [x for c in p.get_payload() for x in leaves(c)]
    return [p]


def tree(p):
    ct = p.get_content_type()
    if ct == "message/rfc822":
        return f"message/rfc822[{tree(p.get_payload()[0])}]"
    if p.is_multipart() and ct != "message/delivery-status":
        return ct + "[" + ",".join(tree(c) for c in p.get_payload()) + "]"
    return ct


def mime_problems(raw, want):
    m = email.message_from_bytes(raw, policy=policy.default)
    probs = []
    if str(m["subject"]) != want["subject"]:
        probs.append(f"subject {str(m['subject'])!r}")
    for f in ("from", "to", "cc"):
        h = m[f]
        got = [[unsurrogate(a.display_name), a.addr_spec] for a in h.addresses] if h is not None else []
        if got != want[f]:
            probs.append(f"{f} {got}")
    if tree(m) != want["structure"]:
        probs.append(f"structure {tree(m)}")
    parts = leaves(m)
    if len(parts) != len(want["parts"]):
        return probs + [f"{len(parts)} parts, expected {len(want['parts'])}"]
    for p, x in zip(parts, want["parts"]):
        ct = p.get_content_type()
        got = {"content_type": ct, "charset": p.get_param("charset"), "disposition": p.get_content_disposition(),
               "filename": p.get_filename(), "content_id": p.get("Content-ID")}
        got["charset"] = str(got["charset"]).lower() if got["charset"] else None
        if ct == "message/delivery-status":
            # Python parses this into header blocks and re-folds them when asked for bytes, so
            # only its type is checked here.
            quirks["message/delivery-status bytes not comparable (re-folded by Python)"] += 1
        else:
            data = normalise(ct, p.get_payload(decode=True) or b"")
            got["size"], got["sha256"] = len(data), hashlib.sha256(data).hexdigest()
        for k, v in got.items():
            if v != x[k]:
                probs.append(f"{x['filename'] or ct}: {k} {v!r} != {x[k]!r}")
    return probs


def walk_files(base, ext=None):
    for r, d, fs in os.walk(base):
        d.sort()
        for n in sorted(fs):
            if ext is None or n.endswith(ext):
                yield os.path.join(r, n)


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def read_format(name, workdir):
    base = build_corpus.materialize(name, workdir) if name in build_corpus.ARCHIVED_FORMATS else os.path.join(F, name)
    if name == "eml":
        return [read_bytes(p) for p in walk_files(base)]
    if name == "maildir":
        out = []
        with contextlib.closing(mailbox.Maildir(os.path.join(base, "avery"), factory=None, create=False)) as md:
            out += [md.get_bytes(k) for k in md.keys()]
            for sub in md.list_folders():
                with contextlib.closing(md.get_folder(sub)) as box:
                    out += [box.get_bytes(k) for k in box.keys()]
        return out
    if name == "mh":
        out = []
        with contextlib.closing(mailbox.MH(os.path.join(base, "avery"), create=False)) as root:
            for f in sorted(root.list_folders()):
                with contextlib.closing(root.get_folder(f)) as box:
                    out += [box.get_bytes(k) for k in box.keys()]
        return out
    if name == "emlx-spec-built":
        out = []
        for p in walk_files(base, ".emlx"):
            n, rest = read_bytes(p).split(b"\n", 1)
            out.append(rest[:int(n)])
        return out
    cls, ext = {"mbox": (mailbox.mbox, ".mbox"), "mmdf": (mailbox.MMDF, ".mmdf"), "babyl": (mailbox.Babyl, ".babyl")}[name]
    out = []
    for p in walk_files(base, ext):
        with contextlib.closing(cls(p, create=False)) as b:
            out += [b.get_bytes(k) for k in b.keys()]
    return out


ok = True
with tempfile.TemporaryDirectory(prefix="mime-edge-verify-") as WORK:
    for name in ("eml", "maildir", "mh", "mbox", "mmdf", "babyl", "emlx-spec-built"):
        raws = read_format(name, WORK)
        seen, bad = [], []
        for raw in raws:
            mid = email.message_from_bytes(raw, policy=policy.compat32).get("Message-ID", "")
            want = by_mid.get(mid)
            if want is None:
                bad.append(f"unknown Message-ID {mid!r}")
                continue
            seen.append(mid)
            if name == "mbox":
                data = raw.replace(b"\r\n", b"\n")
                sep = data.find(b"\n\n")
                raw = data[:sep + 2] + FROM_ESC.sub(b"From ", data[sep + 2:])
            if body_sha256(raw) != want["body_sha256"]:
                bad.append(f"{want['id']}: body bytes differ")
            bad += [f"{want['id']}: {p}" for p in mime_problems(raw, want)]
        if sorted(seen) != sorted(by_mid):
            bad.append(f"messages read {len(seen)}, expected {len(by_mid)} (missing or duplicated)")
        ok &= not bad
        print(f"{'OK ' if not bad else 'BAD'} {name:20} {len(raws):3} messages, bytes and MIME parts checked")
        for b in bad:
            print("    " + b)

    empty = sum(read_bytes(p).count(b"*** EOOH ***\n\n") for p in walk_files(os.path.join(F, "babyl"), ".babyl"))
    print(f"{'OK ' if empty == 0 else 'BAD'} {'babyl: no empty header sections':20}")
    ok &= empty == 0

for q, n in sorted(quirks.items()):
    print(f"note: Python quirk handled ({n}x across formats): {q}")
print("ALL OK" if ok else "MISMATCHES FOUND")
sys.exit(0 if ok else 1)
