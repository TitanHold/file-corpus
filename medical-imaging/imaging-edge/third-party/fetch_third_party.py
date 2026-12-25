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
import hmac
import ipaddress
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SET = os.path.dirname(HERE)
MAX_REDIRECTS = 5


def _is_non_public_ip(host: str) -> bool:
    try:
        addr = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return not addr.is_global


def _validate_https_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").strip().strip("[]").lower()
    if parsed.scheme.lower() != "https" or not host:
        raise ValueError(f"Refusing non-HTTPS URL: {url!r}")
    if parsed.username or parsed.password:
        raise ValueError(f"Refusing URL with credentials: {url!r}")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local") or _is_non_public_ip(host):
        raise ValueError(f"Refusing non-public host {host!r} in URL: {url!r}")
    return url


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        count = getattr(req, "_fc_redirects", 0) + 1
        if count > MAX_REDIRECTS:
            raise urllib.error.HTTPError(newurl, code, f"Too many redirects (>{MAX_REDIRECTS})", headers, fp)
        target = urllib.parse.urljoin(req.full_url, newurl)
        try:
            _validate_https_url(target)
        except ValueError as exc:
            raise urllib.error.HTTPError(target, code, str(exc), headers, fp) from exc
        nxt = super().redirect_request(req, fp, code, msg, headers, target)
        if nxt is not None:
            nxt._fc_redirects = count
        return nxt


def _safe_target_path(rel_file: str) -> str:
    if not isinstance(rel_file, str) or not rel_file.strip() or "\x00" in rel_file:
        raise ValueError(f"Invalid target file path: {rel_file!r}")
    parts = rel_file.split("/")
    if any(p in ("", ".", "..") or "\\" in p or ":" in p for p in parts):
        raise ValueError(f"Unsafe target file path: {rel_file!r}")
    set_real = os.path.realpath(SET)
    target = os.path.abspath(os.path.join(set_real, *parts))
    if os.path.islink(target):
        raise ValueError(f"Refusing to write through symlink: {rel_file!r}")
    target_real = os.path.realpath(target)
    if (os.path.commonpath([set_real, target]) != set_real or target == set_real
            or os.path.commonpath([set_real, target_real]) != set_real or target_real == set_real):
        raise ValueError(f"Target path escapes corpus set directory: {rel_file!r}")
    return target_real


def _atomic_write_bytes(target: str, data: bytes) -> None:
    parent = os.path.dirname(target)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".fetch_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
        os.replace(tmp_path, target)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def main(write: bool) -> int:
    with open(os.path.join(HERE, "sources.json"), encoding="utf-8") as sf:
        sources = json.load(sf)
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    bad = 0
    for entry in sources["files"]:
        try:
            target = _safe_target_path(entry["file"])
            url = _validate_https_url(entry["url"])
            expected_bytes = int(entry["bytes"])
            if expected_bytes < 0:
                raise ValueError(f"Invalid expected byte count: {expected_bytes}")
            req = urllib.request.Request(url, headers={"User-Agent": "file-corpus-fetch/1"})
            with opener.open(req, timeout=60) as r:
                chunks = []
                total = 0
                while True:
                    chunk = r.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > expected_bytes + 1:
                        raise ValueError(f"upstream exceeded expected size ({expected_bytes} bytes)")
                    chunks.append(chunk)
                data = b"".join(chunks)
        except (OSError, ValueError) as e:
            print(f"FAIL {entry.get('file', '<unknown>')}: {e}")
            bad += 1
            continue
        digest = hashlib.sha256(data).hexdigest()
        if not hmac.compare_digest(digest, entry["sha256"]) or len(data) != expected_bytes:
            print(f"BAD  {entry['file']}: upstream now serves {len(data)} bytes, sha256 {digest}")
            bad += 1
            continue
        if write:
            _atomic_write_bytes(target, data)
        print(f"OK   {entry['file']}")
    print("ALL OK" if not bad else f"{bad} file(s) failed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main("--write" in sys.argv[1:]))
