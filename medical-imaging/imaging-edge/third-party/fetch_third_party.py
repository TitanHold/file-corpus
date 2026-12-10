#!/usr/bin/env python3
"""
fetch_third_party.py — Re-download every collected file from the pinned URL recorded in
sources.json and check it against the recorded size and SHA-256. Standard library only.

Usage:
  python3 third-party/fetch_third_party.py           check that every URL still serves the same bytes
  python3 third-party/fetch_third_party.py --write   also (re)write the local copies

Exits non-zero if any URL fails or serves different bytes. Network access is needed, so this
is not part of verify_corpus.py; the repository's CI runs it on demand and once a month.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SET = os.path.dirname(HERE)


def main(write: bool) -> int:
    sources = json.load(open(os.path.join(HERE, "sources.json"), encoding="utf-8"))
    bad = 0
    for entry in sources["files"]:
        try:
            req = urllib.request.Request(entry["url"], headers={"User-Agent": "file-corpus-fetch/1"})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
        except OSError as e:
            print(f"FAIL {entry['file']}: {e}")
            bad += 1
            continue
        digest = hashlib.sha256(data).hexdigest()
        if digest != entry["sha256"] or len(data) != entry["bytes"]:
            print(f"BAD  {entry['file']}: upstream now serves {len(data)} bytes, sha256 {digest}")
            bad += 1
            continue
        if write:
            with open(os.path.join(SET, *entry["file"].split("/")), "wb") as f:
                f.write(data)
        print(f"OK   {entry['file']}")
    print("ALL OK" if not bad else f"{bad} file(s) failed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main("--write" in sys.argv[1:]))
