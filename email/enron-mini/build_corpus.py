#!/usr/bin/env python3
"""
build_corpus.py — Build the mail2mail test corpus from the Enron (CMU/CALO) subset in
source/cmu-maildir, using only the Python standard library.

Every format is written by code that is independent of mail2mail, so the corpus can test
mail2mail's readers without sharing their assumptions. Formats that need a proprietary
writer (Outlook .msg/.pst/.olm) are not produced here; see README.md.

Usage:  python3 build_corpus.py            (rebuilds formats/ and manifest.json)
Deterministic: the same source always yields the same messages and manifest.

Windows checkouts: Maildir file names contain ":" and the CMU files end in ".", both invalid
on Windows, so those two formats (and the source) are stored as .tar.gz archives. Use
materialize() to unpack one when a loose folder is needed.
"""

from __future__ import annotations

import bz2
import email
import email.utils
import gzip
import hashlib
import json
import lzma
import mailbox
import os
import plistlib
import shutil
import tarfile
import tempfile
import time
import zipfile
from email import policy
from typing import Dict, List, Tuple

ROOT = os.path.dirname(os.path.abspath(__file__))
SOURCE_ARCHIVE = os.path.join(ROOT, "source", "cmu-maildir.tar.gz")
SOURCE = ""  # set by main() to the unpacked source folder
ARCHIVED_FORMATS = ("cmu-original", "maildir")
OUT = os.path.join(ROOT, "formats")
FIXED_MTIME = 1009843200  # 2002-01-01T00:00:00Z, for reproducible archives

Message = Tuple[str, str, List[str], bytes]  # (id, custodian, folder parts, raw bytes)


def load_messages() -> List[Message]:
    msgs: List[Message] = []
    for custodian in sorted(os.listdir(SOURCE)):
        base = os.path.join(SOURCE, custodian)
        for root, dirs, files in os.walk(base):
            dirs.sort()
            folder = os.path.relpath(root, base).split(os.sep)
            for name in sorted(files, key=lambda n: (int(n.rstrip(".")) if n.rstrip(".").isdigit() else 10**9, n)):
                with open(os.path.join(root, name), "rb") as f:
                    raw = f.read()
                msg_id = "/".join([custodian] + folder + [name])
                msgs.append((msg_id, custodian, folder, raw))
    return msgs


def body_sha256(raw: bytes) -> str:
    """Hash of the body with line endings normalised to LF and trailing newlines removed."""
    data = raw.replace(b"\r\n", b"\n")
    sep = data.find(b"\n\n")
    body = data[sep + 2:] if sep != -1 else b""
    return hashlib.sha256(body.rstrip(b"\n")).hexdigest()


def manifest_entry(m: Message) -> Dict:
    msg_id, custodian, folder, raw = m
    parsed = email.message_from_bytes(raw, policy=policy.compat32)
    return {
        "id": msg_id,
        "custodian": custodian,
        "folder": "/".join(folder),
        "message_id": parsed.get("Message-ID", ""),
        "date": parsed.get("Date", ""),
        "from": parsed.get("From", ""),
        "to": parsed.get("To", ""),
        "cc": parsed.get("Cc", ""),
        "subject": parsed.get("Subject", ""),
        "attachments": 0,
        "bytes": len(raw),
        "body_sha256": body_sha256(raw),
        "body_has_from_line": any(
            line.startswith(b"From ") for line in raw.replace(b"\r\n", b"\n").split(b"\n\n", 1)[-1].split(b"\n")
        ),
    }


def by_folder(msgs: List[Message]) -> Dict[Tuple[str, Tuple[str, ...]], List[Message]]:
    groups: Dict[Tuple[str, Tuple[str, ...]], List[Message]] = {}
    for m in msgs:
        groups.setdefault((m[1], tuple(m[2])), []).append(m)
    return groups


def envelope_from(raw: bytes) -> Tuple[str, float]:
    parsed = email.message_from_bytes(raw, policy=policy.compat32)
    sender = email.utils.parseaddr(str(parsed.get("From", "")))[1] or "MAILER-DAEMON"
    try:
        ts = email.utils.parsedate_to_datetime(parsed.get("Date")).timestamp()
    except Exception:
        ts = FIXED_MTIME
    return sender, ts


def write_eml_tree(msgs: List[Message]) -> None:
    for msg_id, custodian, folder, raw in msgs:
        path = os.path.join(OUT, "eml", custodian, *folder, os.path.basename(msg_id).rstrip(".") + ".eml")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(raw)


def write_cmu_original(msgs: List[Message]) -> None:
    shutil.copytree(SOURCE, os.path.join(OUT, "cmu-original"))


def deterministic_tar_gz(src_dir: str, dest: str, arcname: str) -> None:
    """tar.gz with sorted entries and fixed timestamps/owners, so rebuilds are byte-identical."""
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
    """Path to a loose copy of formats/<name>, unpacking formats/<name>.tar.gz into workdir if needed."""
    loose = os.path.join(OUT, name)
    if os.path.isdir(loose):
        return loose
    extract_tar(os.path.join(OUT, name + ".tar.gz"), workdir)
    return os.path.join(workdir, name)


def write_maildir(msgs: List[Message]) -> None:
    """Maildir++: each custodian is a Maildir; 'inbox' is the root, other folders are .Name subfolders."""
    os.makedirs(os.path.join(OUT, "maildir"), exist_ok=True)
    for (custodian, folder), group in by_folder(msgs).items():
        root = mailbox.Maildir(os.path.join(OUT, "maildir", custodian), factory=None, create=True)
        parts = list(folder)
        if parts and parts[0] == "inbox":
            parts = parts[1:]
        box = root if not parts else _maildir_folder(root, ".".join(parts))
        for _id, _c, _f, raw in group:
            mm = mailbox.MaildirMessage(raw)
            mm.set_subdir("cur")
            mm.set_flags("S")
            mm.set_date(envelope_from(raw)[1])
            key = box.add(mm)
            # Python names Maildir files from the time, PID and host; rename to a fixed,
            # equally valid unique name so the corpus rebuilds byte for byte.
            seq = MSGS.index((_id, _c, _f, raw)) + 1
            old = os.path.join(box._path, "cur", f"{key}:2,S")
            os.rename(old, os.path.join(box._path, "cur", f"{seq:06d}.enron-corpus:2,S"))
            os.utime(os.path.join(box._path, "cur", f"{seq:06d}.enron-corpus:2,S"), (FIXED_MTIME, FIXED_MTIME))
        box.close()
        root.close()


def _maildir_folder(root: mailbox.Maildir, name: str) -> mailbox.Maildir:
    try:
        return root.get_folder(name)
    except mailbox.NoSuchMailboxError:
        return root.add_folder(name)


def _mbox_like(kind: str, ext: str, factory) -> None:
    for (custodian, folder), group in by_folder(MSGS).items():
        path = os.path.join(OUT, kind, custodian, *folder[:-1], folder[-1] + ext)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        box = factory(path, create=True)
        box.lock()
        for _id, _c, _f, raw in group:
            if kind == "mbox":
                mm = mailbox.mboxMessage(raw)
                sender, ts = envelope_from(raw)
                mm.set_from(sender, time.gmtime(ts))
                box.add(mm)
            elif kind == "mmdf":
                mm = mailbox.MMDFMessage(raw)
                sender, ts = envelope_from(raw)
                mm.set_from(sender, time.gmtime(ts))
                box.add(mm)
            else:
                # Babyl is an Emacs (LF) format. Python's writer finds the header/body boundary by
                # searching for b"\n\n", which a CRLF header block never contains: messages whose
                # body has no blank line would be written with an empty header section.
                box.add(raw.replace(b"\r\n", b"\n"))
        box.flush()
        box.unlock()
        box.close()


def write_mbox(msgs: List[Message]) -> None:
    _mbox_like("mbox", ".mbox", mailbox.mbox)


class _UnmangledMMDF(mailbox.MMDF):
    # MMDF delimits messages with ^A^A^A^A lines, so body lines starting with "From " need no
    # escaping. Python's writer escapes them anyway (shared mbox code); turn that off so the
    # file holds the original bodies.
    _mangle_from_ = False


def write_mmdf(msgs: List[Message]) -> None:
    _mbox_like("mmdf", ".mmdf", _UnmangledMMDF)


def write_babyl(msgs: List[Message]) -> None:
    _mbox_like("babyl", ".babyl", mailbox.Babyl)


def write_mh(msgs: List[Message]) -> None:
    os.makedirs(os.path.join(OUT, "mh"), exist_ok=True)
    for (custodian, folder), group in by_folder(msgs).items():
        box = mailbox.MH(os.path.join(OUT, "mh", custodian), create=True)
        for part in folder:
            try:
                box = box.get_folder(part)
            except mailbox.NoSuchMailboxError:
                box = box.add_folder(part)
        for _id, _c, _f, raw in group:
            box.add(raw)
        box.close()


def write_gmail_takeout_style(msgs: List[Message]) -> None:
    """One mbox with Gmail-style X-Gmail-Labels derived from the folder (simulated, not from Google)."""
    path = os.path.join(OUT, "gmail-takeout-style", "Takeout", "Mail", "All mail Including Spam and Trash.mbox")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    box = mailbox.mbox(path, create=True)
    box.lock()
    for _id, custodian, folder, raw in msgs:
        top = folder[0]
        if top == "inbox":
            labels = ["Inbox"] + [f"{custodian}/{'/'.join(folder[1:])}"] if folder[1:] else ["Inbox"]
        elif "sent" in top:
            labels = ["Sent"]
        elif top == "deleted_items":
            labels = ["Trash"]
        elif top == "drafts":
            labels = ["Drafts"]
        else:
            labels = [f"{custodian}/{'/'.join(folder)}"]
        labels.append("Opened")
        crlf = b"\r\n" if b"\r\n" in raw[:2000] else b"\n"
        tagged = b"X-GM-THRID: " + str(int(hashlib.sha1(_id.encode()).hexdigest()[:15], 16)).encode() + crlf
        tagged += b"X-Gmail-Labels: " + ",".join(labels).encode() + crlf + raw
        mm = mailbox.mboxMessage(tagged)
        sender, ts = envelope_from(raw)
        mm.set_from(sender, time.gmtime(ts))
        box.add(mm)
    box.flush()
    box.unlock()
    box.close()


def write_emlx(msgs: List[Message]) -> None:
    """Apple Mail layout built from the published .emlx description (not produced by Apple Mail)."""
    for idx, (_id, custodian, folder, raw) in enumerate(msgs, 1):
        mbox_dir = os.path.join(OUT, "emlx-spec-built", "V10", custodian, *[f + ".mbox" for f in folder])
        path = os.path.join(mbox_dir, "Data", "Messages", f"{idx}.emlx")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        meta = plistlib.dumps({"date-received": int(envelope_from(raw)[1]), "flags": 1, "remote-id": str(idx)})
        with open(path, "wb") as f:
            f.write(f"{len(raw):>10}\n".encode())
            f.write(raw)
            f.write(meta)


def _fixed(ti: tarfile.TarInfo) -> tarfile.TarInfo:
    ti.mtime = FIXED_MTIME
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    return ti


def write_compressed_and_archives() -> None:
    dest = os.path.join(OUT, "compressed")
    os.makedirs(dest, exist_ok=True)
    inbox = os.path.join(OUT, "mbox", "arnold-j", "inbox.mbox")
    with open(inbox, "rb") as f:
        data = f.read()
    with gzip.GzipFile(os.path.join(dest, "arnold-j-inbox.mbox.gz"), "wb", mtime=FIXED_MTIME) as g:
        g.write(data)
    with open(os.path.join(dest, "arnold-j-inbox.mbox.bz2"), "wb") as f:
        f.write(bz2.compress(data))
    with open(os.path.join(dest, "arnold-j-inbox.mbox.xz"), "wb") as f:
        f.write(lzma.compress(data))
    with zipfile.ZipFile(os.path.join(dest, "allen-p-eml.zip"), "w", zipfile.ZIP_DEFLATED) as z:
        base = os.path.join(OUT, "eml", "allen-p")
        for root, dirs, files in sorted(os.walk(base)):
            dirs.sort()
            for name in sorted(files):
                full = os.path.join(root, name)
                info = zipfile.ZipInfo(os.path.relpath(full, os.path.dirname(base)), date_time=(2002, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                with open(full, "rb") as f:
                    z.writestr(info, f.read())
    for custodian in ("arora-h", "allen-p"):
        deterministic_tar_gz(os.path.join(OUT, "maildir", custodian), os.path.join(dest, f"{custodian}-maildir.tar.gz"), custodian)
    src = os.path.join(OUT, "mbox", "badeer-r")
    with tarfile.open(os.path.join(dest, "badeer-r-mbox.tar"), "w") as t:
        for root, dirs, files in os.walk(src):
            dirs.sort()
            rel_root = os.path.relpath(root, os.path.dirname(src)).replace(os.sep, "/")
            t.add(root, arcname=rel_root, recursive=False, filter=_fixed)
            for f in sorted(files):
                t.add(os.path.join(root, f), arcname=f"{rel_root}/{f}", recursive=False, filter=_fixed)


MSGS: List[Message] = []


def main() -> None:
    global MSGS, SOURCE
    if os.name == "nt":
        raise SystemExit(
            f"Refusing to rebuild {OUT} on Windows (os.name == 'nt'): "
            "Maildir ':' and CMU trailing '.' filenames are incompatible with Windows "
            "and rebuilding here would wipe committed formats/. Run on POSIX."
        )
    with tempfile.TemporaryDirectory(prefix="enron-src-") as workdir:
        with tarfile.open(SOURCE_ARCHIVE) as t:
            t.extractall(workdir, filter="data")
        SOURCE = os.path.join(workdir, "cmu-maildir")
        MSGS = load_messages()
        if os.path.isdir(OUT):
            shutil.rmtree(OUT)
        os.makedirs(OUT)
        write_cmu_original(MSGS)
        write_eml_tree(MSGS)
        write_maildir(MSGS)
        write_mbox(MSGS)
        write_mmdf(MSGS)
        write_babyl(MSGS)
        write_mh(MSGS)
        write_gmail_takeout_style(MSGS)
        write_emlx(MSGS)
        write_compressed_and_archives()
        for name in ARCHIVED_FORMATS:
            deterministic_tar_gz(os.path.join(OUT, name), os.path.join(OUT, name + ".tar.gz"), name)
            shutil.rmtree(os.path.join(OUT, name))

    folders: Dict[str, int] = {}
    for m in MSGS:
        key = f"{m[1]}/{'/'.join(m[2])}"
        folders[key] = folders.get(key, 0) + 1
    manifest = {
        "corpus": "mail2mail-corpus (Enron CMU/CALO subset)",
        "message_count": len(MSGS),
        "custodians": sorted({m[1] for m in MSGS}),
        "folders": folders,
        "subsets": {
            "compressed/arnold-j-inbox.mbox.*": folders["arnold-j/inbox"],
            "compressed/allen-p-eml.zip": sum(v for k, v in folders.items() if k.startswith("allen-p/")),
            "compressed/arora-h-maildir.tar.gz": sum(v for k, v in folders.items() if k.startswith("arora-h/")),
            "compressed/allen-p-maildir.tar.gz": sum(v for k, v in folders.items() if k.startswith("allen-p/")),
            "compressed/badeer-r-mbox.tar": sum(v for k, v in folders.items() if k.startswith("badeer-r/")),
        },
        "messages": [manifest_entry(m) for m in MSGS],
    }
    with open(os.path.join(ROOT, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, indent=1, sort_keys=False)
        f.write("\n")
    print(f"Built {len(MSGS)} messages into {OUT}")


if __name__ == "__main__":
    main()
