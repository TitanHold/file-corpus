#!/usr/bin/env python3
"""
build_corpus.py: write the config-edge corpus (formats/ and manifest.json) from source/spec.json.

Usage:  python3 build_corpus.py      (Python 3.12+, standard library only)

Text items are written with `\\n` turned into the item's line end (LF or CRLF; "raw" keeps the text as
it is) and encoded with the item's encoding (utf-8, utf-8-sig, utf-16-le-bom, windows-1252). Items
made of `parts` join text and byte pieces. Three kinds are generated from other files of the set:
checksum lists, the Gentoo Manifest and the distfile tar. The output is byte-identical on every
platform and Python version: nothing depends on zlib, the locale or the clock.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
from typing import Dict

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "formats")
MTIME = 1767323046  # 2026-01-02T03:04:06Z


def encode(text: str, encoding: str) -> bytes:
    if encoding == "utf-8-sig":
        return b"\xef\xbb\xbf" + text.encode("utf-8")
    if encoding == "utf-16-le-bom":
        return b"\xff\xfe" + text.encode("utf-16-le")
    return text.encode(encoding)


def text_bytes(it: Dict) -> bytes:
    nl = {"LF": "\n", "CRLF": "\r\n", "raw": None}[it["newline"]]
    if "text" in it:
        t = it["text"]
        if nl:
            assert "\r" not in t, it["id"]
            t = t.replace("\n", nl)
        return encode(t, it["encoding"])
    out = bytearray()
    for p in it["parts"]:
        if isinstance(p, dict):
            out += base64.b64decode(p["b64"])
        else:
            out += encode(p.replace("\n", nl) if nl else p, it["encoding"])
    return bytes(out)


def make_tar(members) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for m in members:
            ti = tarfile.TarInfo(m["name"])
            ti.mtime, ti.uid, ti.gid, ti.uname, ti.gname, ti.mode = MTIME, 0, 0, "root", "root", m["mode"]
            if m["type"] == "dir":
                ti.type = tarfile.DIRTYPE
                tf.addfile(ti)
            else:
                data = m["data"].encode()
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def text_props(data: bytes, encoding: str) -> Dict:
    bom = data.startswith(b"\xef\xbb\xbf") or data.startswith(b"\xff\xfe")
    if encoding == "utf-16-le-bom":
        text = data[2:].decode("utf-16-le")
    else:
        text = data.decode("windows-1252" if encoding == "windows-1252" else "utf-8", errors="replace")
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    newline = "none" if not crlf and not lf else "CRLF" if crlf and not lf else "LF" if lf and not crlf else "mixed"
    return {"encoding": encoding, "bom": bom, "newline": newline, "final_newline": text.endswith("\n"),
            "lines": text.count("\n") + (0 if text.endswith("\n") or not text else 1)}


def main() -> int:
    spec = json.load(open(os.path.join(ROOT, "source", "spec.json"), encoding="utf-8"))
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    written: Dict[str, bytes] = {}
    items = []
    later = [it for it in spec["items"] if it.get("generated")]
    for it in [it for it in spec["items"] if not it.get("generated")] + later:
        if it.get("generated") == "sums":
            nl = "\r\n" if it.get("newline") == "CRLF" else "\n"
            lines = []
            for mode, name in it["lines"]:
                h = hashlib.new(it["algo"], written[f"checksums/{name}"]).hexdigest()
                h = h.upper() if it.get("upper") else h
                lines.append({"text": f"{h}  {name}", "binary": f"{h} *{name}",
                              "tag": f"{it['algo'].upper()} ({name}) = {h}"}[mode] + nl)
            data = "".join(lines).encode("ascii")
        elif it.get("generated") == "manifest-dist":
            d = written[it["dist"]]
            data = (f"DIST {os.path.basename(it['dist'])} {len(d)} BLAKE2B {hashlib.blake2b(d).hexdigest()} "
                    f"SHA512 {hashlib.sha512(d).hexdigest()}\n").encode("ascii")
        elif "tar_members" in it:
            data = make_tar(it["tar_members"])
        else:
            data = text_bytes(it)
        path = os.path.join(OUT, it["file"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        os.chmod(path, it.get("mode", 0o644))
        written[it["file"]] = data
        rec = {"id": it["id"], "kind": it["kind"], "file": it["file"], "covers": it["covers"], "valid": it["valid"]}
        if "invalid_because" in it:
            rec["invalid_because"] = it["invalid_because"]
        rec.update({"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        if it["kind"] != "tar-distfile":
            rec["text"] = text_props(data, it["encoding"])
        if "mode" in it:
            rec["mode"] = oct(it["mode"])
        rec["expect"] = it["expect"]
        items.append(rec)
    order = {it["id"]: k for k, it in enumerate(spec["items"])}
    items.sort(key=lambda r: order[r["id"]])
    kinds: Dict[str, int] = {}
    for r in items:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    manifest = {"corpus": "config-edge (documentation markup, configuration, patches, checksums, scripts, logs; "
                          "hand-specified)", "item_count": len(items), "by_kind": dict(sorted(kinds.items())),
                "items": items}
    with open(os.path.join(ROOT, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"wrote {len(items)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
