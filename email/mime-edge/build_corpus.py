#!/usr/bin/env python3
"""
build_corpus.py — Build the MIME edge-case corpus from source/eml and source/expected.json,
using only the Python standard library (3.12 or later).

source/make_sources.py writes the messages byte for byte and records what each one is meant
to contain; this script lays the same bytes out in every mailbox format the standard library
can write and writes manifest.json. Rebuilding gives byte-identical output.

Usage:  python3 build_corpus.py            (rebuilds formats/ and manifest.json)

Maildir file names contain ":", which Windows can't check out, so Maildir is stored as a
.tar.gz archive. Use materialize() to unpack it when a loose folder is needed.
"""

from __future__ import annotations

import email
import email.utils
import gzip
import hashlib
import json
import mailbox
import os
import plistlib
import shutil
import tarfile
import tempfile
import time
from email import policy
from typing import Dict, List, Tuple

ROOT = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.join(ROOT, "source")
OUT = os.path.join(ROOT, "formats")
ARCHIVED_FORMATS = ("maildir",)
FIXED_MTIME = 1767225600  # 2026-01-01T00:00:00Z, for reproducible archives

Message = Tuple[Dict, bytes]  # (expected entry, raw bytes)


def load_messages() -> List[Message]:
    expected = json.load(open(os.path.join(SOURCE, "expected.json"), encoding="utf-8"))
    out = []
    for e in expected:
        with open(os.path.join(SOURCE, "eml", *e["file"].split("/")), "rb") as f:
            out.append((e, f.read()))
    return out


def body_sha256(raw: bytes) -> str:
    """Hash of the whole body with line endings normalised to LF and trailing newlines removed
    (same definition as email/enron-mini)."""
    data = raw.replace(b"\r\n", b"\n")
    sep = data.find(b"\n\n")
    body = data[sep + 2:] if sep != -1 else b""
    return hashlib.sha256(body.rstrip(b"\n")).hexdigest()


def envelope_from(raw: bytes) -> Tuple[str, float]:
    parsed = email.message_from_bytes(raw, policy=policy.compat32)
    sender = email.utils.parseaddr(str(parsed.get("From", "")))[1] or "MAILER-DAEMON"
    return sender, email.utils.parsedate_to_datetime(parsed.get("Date")).timestamp()


def by_folder(msgs: List[Message]) -> Dict[str, List[Message]]:
    groups: Dict[str, List[Message]] = {}
    for m in msgs:
        groups.setdefault(m[0]["folder"], []).append(m)
    return groups


def _fixed(ti: tarfile.TarInfo) -> tarfile.TarInfo:
    ti.mtime = FIXED_MTIME
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    return ti


def deterministic_tar_gz(src_dir: str, dest: str, arcname: str) -> None:
    with open(dest, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=FIXED_MTIME) as gz:
        with tarfile.open(fileobj=gz, mode="w") as t:
            entries = []
            for root, dirs, files in os.walk(src_dir):
                dirs.sort()
                entries.append(root)
                entries += [os.path.join(root, f) for f in sorted(files)]
            for path in entries:
                rel = os.path.relpath(path, src_dir)
                name = arcname if rel == "." else arcname + "/" + rel.replace(os.sep, "/")
                t.add(path, arcname=name, recursive=False, filter=_fixed)


def _extract_filter(member: tarfile.TarInfo, dest_path: str) -> tarfile.TarInfo | None:
    member = tarfile.data_filter(member, dest_path)
    if member is not None and os.name == "nt" and ":" in member.name:
        # Windows NTFS interprets ':' as an Alternate Data Stream, leaving 0-byte base files.
        member = member.replace(name=member.name.replace(":", "!"))
    return member


def extract_tar(archive_path: str, workdir: str) -> None:
    with tarfile.open(archive_path) as t:
        t.extractall(workdir, filter=_extract_filter)


def materialize(name: str, workdir: str) -> str:
    loose = os.path.join(OUT, name)
    if os.path.isdir(loose):
        return loose
    extract_tar(os.path.join(OUT, name + ".tar.gz"), workdir)
    return os.path.join(workdir, name)


def write_eml(msgs: List[Message]) -> None:
    for e, raw in msgs:
        path = os.path.join(OUT, "eml", *e["file"].split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(raw)


def write_maildir(msgs: List[Message]) -> None:
    """Maildir++: inbox is the root, other folders are .Name subfolders; flag S."""
    os.makedirs(os.path.join(OUT, "maildir"))
    root = mailbox.Maildir(os.path.join(OUT, "maildir", "avery"), factory=None, create=True)
    seq = 0
    for folder, group in by_folder(msgs).items():
        box = root if folder == "inbox" else root.add_folder(folder.capitalize())
        for _e, raw in group:
            seq += 1
            mm = mailbox.MaildirMessage(raw)
            mm.set_subdir("cur")
            mm.set_flags("S")
            key = box.add(mm)
            new = os.path.join(box._path, "cur", f"{seq:06d}.mime-edge:2,S")
            os.rename(os.path.join(box._path, "cur", f"{key}:2,S"), new)
            os.utime(new, (FIXED_MTIME, FIXED_MTIME))
    root.close()


class _UnmangledMMDF(mailbox.MMDF):
    _mangle_from_ = False  # MMDF framing needs no From escaping; see email/enron-mini/README.md


def write_mbox_like(msgs: List[Message], kind: str) -> None:
    factory, ext = {"mbox": (mailbox.mbox, ".mbox"), "mmdf": (_UnmangledMMDF, ".mmdf"), "babyl": (mailbox.Babyl, ".babyl")}[kind]
    for folder, group in by_folder(msgs).items():
        path = os.path.join(OUT, kind, folder + ext)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        box = factory(path, create=True)
        box.lock()
        for _e, raw in group:
            if kind == "babyl":
                # LF only: Python's Babyl writer looks for b"\n\n" to find the end of the headers.
                box.add(raw.replace(b"\r\n", b"\n"))
                continue
            mm = (mailbox.mboxMessage if kind == "mbox" else mailbox.MMDFMessage)(raw)
            sender, ts = envelope_from(raw)
            mm.set_from(sender, time.gmtime(ts))
            box.add(mm)
        box.flush()
        box.unlock()
        box.close()


def write_mh(msgs: List[Message]) -> None:
    os.makedirs(os.path.join(OUT, "mh"))
    root = mailbox.MH(os.path.join(OUT, "mh", "avery"), create=True)
    for folder, group in by_folder(msgs).items():
        box = root.add_folder(folder)
        for _e, raw in group:
            box.add(raw)
    root.close()


def write_emlx(msgs: List[Message]) -> None:
    """Apple Mail layout built from the published .emlx description (not produced by Apple Mail)."""
    for idx, (e, raw) in enumerate(msgs, 1):
        path = os.path.join(OUT, "emlx-spec-built", "V10", "avery", e["folder"].capitalize() + ".mbox",
                            "Data", "Messages", f"{idx}.emlx")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        meta = plistlib.dumps({"date-received": int(envelope_from(raw)[1]), "flags": 1, "remote-id": str(idx)})
        with open(path, "wb") as f:
            f.write(f"{len(raw):>10}\n".encode() + raw + meta)


def main() -> None:
    if os.name == "nt":
        raise SystemExit(
            f"Refusing to rebuild {OUT} on Windows (os.name == 'nt'): "
            "Maildir ':' filenames are incompatible with Windows and rebuilding here "
            "would wipe committed formats/. Run on POSIX."
        )
    msgs = load_messages()
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    write_eml(msgs)
    write_maildir(msgs)
    for kind in ("mbox", "mmdf", "babyl"):
        write_mbox_like(msgs, kind)
    write_mh(msgs)
    write_emlx(msgs)
    for name in ARCHIVED_FORMATS:
        deterministic_tar_gz(os.path.join(OUT, name), os.path.join(OUT, name + ".tar.gz"), name)
        shutil.rmtree(os.path.join(OUT, name))

    folders: Dict[str, int] = {}
    for e, _raw in msgs:
        folders[e["folder"]] = folders.get(e["folder"], 0) + 1
    entries = []
    for e, raw in msgs:
        body = raw.replace(b"\r\n", b"\n").split(b"\n\n", 1)[-1]
        entries.append({**e, "bytes": len(raw), "body_sha256": body_sha256(raw),
                        "body_has_from_line": any(l.startswith(b"From ") for l in body.split(b"\n"))})
    manifest = {
        "corpus": "mime-edge (hand-specified MIME, attachment, HTML and charset cases)",
        "message_count": len(msgs),
        "folders": folders,
        "attachments": sum(e["attachments"] for e, _ in msgs),
        "messages": entries,
    }
    with open(os.path.join(ROOT, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"Built {len(msgs)} messages into {OUT}")


if __name__ == "__main__":
    main()
