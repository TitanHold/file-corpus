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
import http.client
import ipaddress
import json
import os
import socket
import ssl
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


def _resolve_global_ip(host: str, port: int) -> str:
    """Resolve host via DNS, verify every returned IP is global, and return one pinned IP."""
    clean = host.strip().strip("[]").lower()
    if clean in {"localhost", "localhost.localdomain"} or clean.endswith(".local"):
        raise ValueError(f"Refusing non-public host {clean!r}")
    if _is_non_public_ip(clean):
        raise ValueError(f"Refusing non-public IP {clean!r}")
    infos = socket.getaddrinfo(clean, port, type=socket.SOCK_STREAM)
    if not infos:
        raise ValueError(f"DNS lookup returned no addresses for {clean!r}")
    pinned: str | None = None
    for info in infos:
        ip_str = info[4][0].split("%", 1)[0]
        addr = ipaddress.ip_address(ip_str)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        if not addr.is_global:
            raise ValueError(f"Refusing host {clean!r}: resolved to non-public address {ip_str!r}")
        if pinned is None:
            pinned = ip_str
    assert pinned is not None
    return pinned


def _make_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection that validates DNS results against SSRF and dials the pinned global IP."""

    def connect(self) -> None:
        pinned_ip = _resolve_global_ip(self.host, self.port)
        raw_sock = socket.create_connection((pinned_ip, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self.sock = raw_sock
            self._tunnel()
        ctx = self._context if self._context is not None else _make_ssl_context()
        self.sock = ctx.wrap_socket(raw_sock, server_hostname=self.host)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PinnedHTTPSConnection, req, context=self._context)


def _validate_https_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").strip().strip("[]").lower()
    if parsed.scheme.lower() != "https" or not host:
        raise ValueError(f"Refusing non-HTTPS URL: {url!r}")
    if parsed.username or parsed.password:
        raise ValueError(f"Refusing URL with credentials: {url!r}")
    port = parsed.port or 443
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local") or _is_non_public_ip(host):
        raise ValueError(f"Refusing non-public host {host!r} in URL: {url!r}")
    _resolve_global_ip(host, port)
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
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _PinnedHTTPSHandler(context=_make_ssl_context()),
        _SafeRedirectHandler(),
    )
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
