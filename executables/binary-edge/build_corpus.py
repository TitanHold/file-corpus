#!/usr/bin/env python3
"""
build_corpus.py: write the binary-edge corpus (ELF and PE executables, a signed kernel module, a
signed EFI application, X.509 certificates, CMS and PKCS#12 files, minisign and signify signatures)
from source/spec.json, and write manifest.json.

Usage:  python3 build_corpus.py      (Python 3.12+, standard library only)

Nothing here runs a compiler, linker, openssl or signing tool. Every file is written from its
specification: ELF (System V gABI and the x86-64 and AArch64 psABIs), the kernel's module signature
layout (scripts/sign-file.c), PE/COFF (Microsoft PE format), Authenticode (Windows Authenticode PE
Signature Format), X.509 (RFC 5280), CMS (RFC 5652), PKCS#12 (RFC 7292), RSA PKCS#1 v1.5 (RFC 8017),
Ed25519 (RFC 8032), minisign and signify. Keys are TEST keys from public seeds; times and serials
are fixed, and RSA PKCS#1 v1.5 and Ed25519 are deterministic, so the output is byte-identical
everywhere.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import json
import os
import shutil
import struct
from typing import Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "formats")
SPEC = json.load(open(os.path.join(ROOT, "source", "spec.json"), encoding="utf-8"))
T0 = 1767323046


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def write(rel: str, data: bytes) -> None:
    path = os.path.join(OUT, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def align(n: int, a: int) -> int:
    return (n + a - 1) // a * a


# ================================================================ DER (X.690)

def der_len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def tlv(tag: int, body: bytes) -> bytes:
    return bytes([tag]) + der_len(len(body)) + body


def seq(*items: bytes) -> bytes:
    return tlv(0x30, b"".join(items))


def der_body(b: bytes) -> bytes:
    n = b[1]
    if n < 0x80:
        return b[2:2 + n]
    k = n & 0x7F
    return b[2 + k:2 + k + int.from_bytes(b[2:2 + k], "big")]


def der_set(*items: bytes, sort: bool = True) -> bytes:
    return tlv(0x31, b"".join(sorted(items) if sort else items))


def integer(v: int) -> bytes:
    b = v.to_bytes(max(1, (v.bit_length() + 8) // 8), "big")
    return tlv(0x02, b)


def oid(dotted: str) -> bytes:
    parts = [int(x) for x in dotted.split(".")]
    body = bytearray([40 * parts[0] + parts[1]])
    for p in parts[2:]:
        chunk = [p & 0x7F]
        p >>= 7
        while p:
            chunk.append(0x80 | (p & 0x7F))
            p >>= 7
        body += bytes(reversed(chunk))
    return tlv(0x06, bytes(body))


def octets(b: bytes) -> bytes:
    return tlv(0x04, b)


def bitstring(b: bytes, unused: int = 0) -> bytes:
    return tlv(0x03, bytes([unused]) + b)


def ctx(n: int, body: bytes, constructed: bool = True) -> bytes:
    return tlv((0xA0 if constructed else 0x80) | n, body)


NULL = b"\x05\x00"
OID = {
    "rsaEncryption": "1.2.840.113549.1.1.1", "sha256WithRSAEncryption": "1.2.840.113549.1.1.11",
    "sha256": "2.16.840.1.101.3.4.2.1", "sha1": "1.3.14.3.2.26",
    "data": "1.2.840.113549.1.7.1", "signedData": "1.2.840.113549.1.7.2",
    "contentType": "1.2.840.113549.1.9.3", "messageDigest": "1.2.840.113549.1.9.4",
    "signingTime": "1.2.840.113549.1.9.5", "friendlyName": "1.2.840.113549.1.9.20",
    "localKeyID": "1.2.840.113549.1.9.21", "x509Certificate": "1.2.840.113549.1.9.22.1",
    "keyBag": "1.2.840.113549.1.12.10.1.1", "certBag": "1.2.840.113549.1.12.10.1.3",
    "C": "2.5.4.6", "O": "2.5.4.10", "OU": "2.5.4.11", "CN": "2.5.4.3",
    "subjectKeyIdentifier": "2.5.29.14", "keyUsage": "2.5.29.15", "basicConstraints": "2.5.29.19",
    "extKeyUsage": "2.5.29.37", "authorityKeyIdentifier": "2.5.29.35", "codeSigning": "1.3.6.1.5.5.7.3.3",
    "spcIndirectData": "1.3.6.1.4.1.311.2.1.4", "spcPeImageData": "1.3.6.1.4.1.311.2.1.15",
    "spcStatementType": "1.3.6.1.4.1.311.2.1.11", "spcSpOpusInfo": "1.3.6.1.4.1.311.2.1.12",
    "individualCodeSigning": "1.3.6.1.4.1.311.2.1.21",
}
ALG_SHA256 = seq(oid(OID["sha256"]), NULL)
ALG_RSA = seq(oid(OID["rsaEncryption"]), NULL)
ALG_SHA256_RSA = seq(oid(OID["sha256WithRSAEncryption"]), NULL)


def utctime(t: int) -> bytes:
    return tlv(0x17, datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%y%m%d%H%M%SZ").encode())


def name(rdns: List[List[str]]) -> bytes:
    out = []
    for k, v in rdns:
        tag = 0x13 if k == "C" or all(c.isascii() and (c.isalnum() or c in " '()+,-./:=?") for c in v) else 0x0C
        out.append(der_set(seq(oid(OID[k]), tlv(tag, v.encode("utf-8")))))
    return seq(*out)


# ================================================================ RSA PKCS#1 v1.5 (RFC 8017)

class RSAKey:
    def __init__(self, k: Dict) -> None:
        self.p, self.q, self.e = int(k["p"], 16), int(k["q"], 16), k["e"]
        self.n = self.p * self.q
        self.d = pow(self.e, -1, (self.p - 1) * (self.q - 1))
        self.size = (self.n.bit_length() + 7) // 8

    def public_der(self) -> bytes:
        return seq(integer(self.n), integer(self.e))

    def spki(self) -> bytes:
        return seq(ALG_RSA, bitstring(self.public_der()))

    def private_pkcs1(self) -> bytes:
        p, q, d = self.p, self.q, self.d
        return seq(integer(0), integer(self.n), integer(self.e), integer(d), integer(p), integer(q),
                   integer(d % (p - 1)), integer(d % (q - 1)), integer(pow(q, -1, p)))

    def pkcs8(self) -> bytes:
        return seq(integer(0), ALG_RSA, octets(self.private_pkcs1()))

    def sign_sha256(self, data: bytes) -> bytes:
        digest_info = seq(ALG_SHA256, octets(hashlib.sha256(data).digest()))
        em = b"\x00\x01" + b"\xff" * (self.size - 3 - len(digest_info)) + b"\x00" + digest_info
        return pow(int.from_bytes(em, "big"), self.d, self.n).to_bytes(self.size, "big")


# ================================================================ Ed25519 (RFC 8032, section 5.1)

ED_P = 2 ** 255 - 19
ED_L = 2 ** 252 + 27742317777372353535851937790883648493
ED_D = -121665 * pow(121666, -1, ED_P) % ED_P
ED_I = pow(2, (ED_P - 1) // 4, ED_P)


def ed_recover_x(y: int, sign: int) -> int:
    x2 = (y * y - 1) * pow(ED_D * y * y + 1, -1, ED_P) % ED_P
    x = pow(x2, (ED_P + 3) // 8, ED_P)
    if (x * x - x2) % ED_P:
        x = x * ED_I % ED_P
    return ED_P - x if x & 1 != sign else x


ED_BY = 4 * pow(5, -1, ED_P) % ED_P
ED_B = (ed_recover_x(ED_BY, 0), ED_BY, 1, ed_recover_x(ED_BY, 0) * ED_BY % ED_P)


def ed_add(P: Tuple, Q: Tuple) -> Tuple:
    A = (P[1] - P[0]) * (Q[1] - Q[0]) % ED_P
    B = (P[1] + P[0]) * (Q[1] + Q[0]) % ED_P
    C = 2 * P[3] * Q[3] * ED_D % ED_P
    D = 2 * P[2] * Q[2] % ED_P
    E, F, G, H = B - A, D - C, D + C, B + A
    return (E * F % ED_P, G * H % ED_P, F * G % ED_P, E * H % ED_P)


def ed_mul(s: int, P: Tuple) -> Tuple:
    Q = (0, 1, 1, 0)
    while s:
        if s & 1:
            Q = ed_add(Q, P)
        P = ed_add(P, P)
        s >>= 1
    return Q


def ed_compress(P: Tuple) -> bytes:
    zi = pow(P[2], -1, ED_P)
    x, y = P[0] * zi % ED_P, P[1] * zi % ED_P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


class Ed25519Key:
    def __init__(self, seed_hex: str) -> None:
        h = hashlib.sha512(bytes.fromhex(seed_hex)).digest()
        a = int.from_bytes(h[:32], "little")
        a &= (1 << 254) - 8
        a |= 1 << 254
        self.a, self.prefix = a, h[32:]
        self.public = ed_compress(ed_mul(a, ED_B))

    def sign(self, msg: bytes) -> bytes:
        r = int.from_bytes(hashlib.sha512(self.prefix + msg).digest(), "little") % ED_L
        R = ed_compress(ed_mul(r, ED_B))
        k = int.from_bytes(hashlib.sha512(R + self.public + msg).digest(), "little") % ED_L
        return R + ((r + k * self.a) % ED_L).to_bytes(32, "little")


# ================================================================ X.509 (RFC 5280)

KU_BITS = ["digitalSignature", "nonRepudiation", "keyEncipherment", "dataEncipherment", "keyAgreement",
           "keyCertSign", "cRLSign"]


def key_usage(names: List[str]) -> bytes:
    v = 0
    for n in names:
        v |= 0x80 >> KU_BITS.index(n)
    unused = (v & -v).bit_length() - 1 if v else 0
    return bitstring(bytes([v]), unused)


class Certs:
    def __init__(self) -> None:
        self.keys = {k: RSAKey(v) for k, v in SPEC["keys"].items() if "p" in v}
        self.der: Dict[str, bytes] = {}
        self.ski: Dict[str, bytes] = {}
        for cid in ("root", "leaf"):
            self.make(cid)

    def make(self, cid: str) -> None:
        c = SPEC["certs"][cid]
        key = self.keys[c["key"]]
        self.ski[cid] = hashlib.sha1(key.public_der()).digest()
        exts = [seq(oid(OID["basicConstraints"]), b"\x01\x01\xff", octets(seq(b"\x01\x01\xff") if c["ca"] else seq())),
                seq(oid(OID["keyUsage"]), b"\x01\x01\xff", octets(key_usage(c["key_usage"])))]
        if c["eku"]:
            exts.append(seq(oid(OID["extKeyUsage"]), octets(seq(*[oid(OID[x]) for x in c["eku"]]))))
        exts.append(seq(oid(OID["subjectKeyIdentifier"]), octets(octets(self.ski[cid]))))
        if c["issuer"] != cid:
            exts.append(seq(oid(OID["authorityKeyIdentifier"]), octets(seq(ctx(0, self.ski[c["issuer"]], False)))))
        tbs = seq(ctx(0, integer(2)), integer(c["serial"]), ALG_SHA256_RSA, name(SPEC["certs"][c["issuer"]]["subject"]),
                  seq(utctime(c["not_before"]), utctime(c["not_after"])), name(c["subject"]), key.spki(),
                  ctx(3, seq(*exts)))
        signer = self.keys[SPEC["certs"][c["issuer"]]["key"]]
        self.der[cid] = seq(tbs, ALG_SHA256_RSA, bitstring(signer.sign_sha256(tbs)))

    def issuer_serial(self, cid: str) -> bytes:
        c = SPEC["certs"][cid]
        return seq(name(SPEC["certs"][c["issuer"]]["subject"]), integer(c["serial"]))


def pem(label: str, der: bytes, width: int = 64, eol: str = "\n") -> bytes:
    b = base64.b64encode(der).decode()
    lines = [f"-----BEGIN {label}-----"] + [b[k:k + width] for k in range(0, len(b), width)] + [f"-----END {label}-----"]
    return (eol.join(lines) + eol).encode()


# ================================================================ CMS SignedData (RFC 5652)

def signed_data(certs: Certs, signer: str, content_type: str, econtent: Optional[bytes],
                signed_attrs: Optional[List[bytes]], include: List[str], message: bytes) -> bytes:
    """message is what the signature covers when there are no signed attributes."""
    key = certs.keys[SPEC["certs"][signer]["key"]]
    if signed_attrs is not None:
        attrs = der_set(*signed_attrs)
        sig = key.sign_sha256(attrs)
        sattr = b"\xa0" + attrs[1:]  # [0] IMPLICIT SET
    else:
        sig = key.sign_sha256(message)
        sattr = b""
    si = seq(integer(1), certs.issuer_serial(signer), ALG_SHA256, sattr, ALG_RSA, octets(sig))
    eci = seq(oid(OID[content_type]), ctx(0, econtent) if econtent is not None else b"")
    body = [integer(1), der_set(ALG_SHA256), eci]
    if include:
        body.append(ctx(0, b"".join(sorted(certs.der[c] for c in include))))  # DER: SET OF in sorted order
    body.append(der_set(si))
    return seq(oid(OID["signedData"]), ctx(0, seq(*body)))


def attr(name_: str, *values: bytes) -> bytes:
    return seq(oid(OID[name_]), der_set(*values))


# ================================================================ PKCS#12 (RFC 7292)

def p12_kdf(password: str, salt: bytes, ident: int, iters: int, n: int) -> bytes:
    """RFC 7292 appendix B.2 with SHA-256 (u = 32, v = 64)."""
    u, v = 32, 64
    pw = (password + "\0").encode("utf-16-be")
    D = bytes([ident]) * v
    S = (salt * ((v * ((len(salt) + v - 1) // v)) // len(salt) + 1))[:v * ((len(salt) + v - 1) // v)]
    P = (pw * ((v * ((len(pw) + v - 1) // v)) // len(pw) + 1))[:v * ((len(pw) + v - 1) // v)]
    I = bytearray(S + P)
    out = b""
    while len(out) < n:
        A = D + bytes(I)
        for _ in range(iters):
            A = hashlib.sha256(A).digest()
        out += A
        B = (A * (v // u + 1))[:v]
        Bn = int.from_bytes(B, "big") + 1
        for j in range(0, len(I), v):
            Ij = (int.from_bytes(I[j:j + v], "big") + Bn) % (1 << (8 * v))
            I[j:j + v] = Ij.to_bytes(v, "big")
    return out[:n]


def build_p12(certs: Certs, item: Dict) -> Tuple[bytes, Dict]:
    local_id = hashlib.sha1(certs.der["leaf"]).digest()
    friendly = "File Corpus TEST Code Signing"
    leaf_attrs = der_set(attr("friendlyName", tlv(0x1E, friendly.encode("utf-16-be"))),
                         attr("localKeyID", octets(local_id)))

    def cert_bag(cid: str, attrs: bytes) -> bytes:
        return seq(oid(OID["certBag"]), ctx(0, seq(oid(OID["x509Certificate"]), ctx(0, octets(certs.der[cid])))),
                   *([attrs] if attrs else []))

    certs_safe = seq(cert_bag("leaf", leaf_attrs), cert_bag("root", b""))
    key_safe = seq(seq(oid(OID["keyBag"]), ctx(0, certs.keys["leaf"].pkcs8()), leaf_attrs))
    auth_safe = seq(seq(oid(OID["data"]), ctx(0, octets(certs_safe))), seq(oid(OID["data"]), ctx(0, octets(key_safe))))
    salt = hashlib.sha256(b"file-corpus p12 mac salt").digest()[:8]
    mac_key = p12_kdf(item["password"], salt, 3, item["iterations"], 32)
    mac = hmac.new(mac_key, auth_safe, hashlib.sha256).digest()
    pfx = seq(integer(3), seq(oid(OID["data"]), ctx(0, octets(auth_safe))),
              seq(seq(ALG_SHA256, octets(mac)), octets(salt), integer(item["iterations"])))
    return pfx, {"password": item["password"], "mac": "hmac-sha256", "mac_iterations": item["iterations"],
                 "mac_salt": salt.hex(), "friendly_name": friendly, "local_key_id": local_id.hex(),
                 "bags": ["certBag:leaf", "certBag:root", "keyBag:leaf"]}


# ================================================================ ELF (System V gABI)

SHT = {"NULL": 0, "PROGBITS": 1, "SYMTAB": 2, "STRTAB": 3, "RELA": 4, "HASH": 5, "DYNAMIC": 6, "NOTE": 7,
       "NOBITS": 8, "DYNSYM": 11}
SHF_W, SHF_A, SHF_X, SHF_MS, SHF_INFO = 1, 2, 4, 0x30, 0x40


class Strtab:
    def __init__(self) -> None:
        self.data = bytearray(b"\0")
        self.idx: Dict[str, int] = {"": 0}

    def add(self, s: str) -> int:
        if s not in self.idx:
            self.idx[s] = len(self.data)
            self.data += s.encode() + b"\0"
        return self.idx[s]


def elf_sym(name_off: int, info: int, shndx: int, value: int, size: int) -> bytes:
    return struct.pack("<IBBHQQ", name_off, info, 0, shndx, value, size)


def sysv_hash(name_: bytes) -> int:
    h = 0
    for c in name_:
        h = ((h << 4) + c) & 0xFFFFFFFF
        g = h & 0xF0000000
        if g:
            h ^= g >> 24
        h &= ~g & 0xFFFFFFFF
    return h


class ElfWriter:
    """Lay out sections at given offsets, then append .shstrtab and the section header table."""

    def __init__(self, machine: int, etype: int) -> None:
        self.machine, self.etype = machine, etype
        self.img = bytearray()
        self.sections: List[Dict] = [{"name": "", "type": 0, "flags": 0, "addr": 0, "off": 0, "size": 0, "link": 0,
                                      "info": 0, "align": 0, "entsize": 0}]
        self.phdrs: List[Tuple] = []
        self.entry = 0

    def place(self, off: int, data: bytes) -> None:
        if len(self.img) < off + len(data):
            self.img += bytes(off + len(data) - len(self.img))
        self.img[off:off + len(data)] = data

    def section(self, name_: str, typ: str, flags: int, off: int, data: bytes, addr: int = 0, link: int = 0,
                info: int = 0, align_: int = 1, entsize: int = 0) -> int:
        self.place(off, data)
        self.sections.append({"name": name_, "type": SHT[typ], "flags": flags, "addr": addr, "off": off,
                              "size": len(data), "link": link, "info": info, "align": align_, "entsize": entsize})
        return len(self.sections) - 1

    def finish(self) -> bytes:
        sh = Strtab()
        for s in self.sections:
            sh.add(s["name"])
        sh.add(".shstrtab")
        idx = self.section(".shstrtab", "STRTAB", 0, len(self.img), bytes(sh.data))
        shoff = align(len(self.img), 8)
        table = b"".join(struct.pack("<IIQQQQIIQQ", sh.idx[s["name"]], s["type"], s["flags"], s["addr"], s["off"],
                                     s["size"], s["link"], s["info"], s["align"], s["entsize"])
                         for s in self.sections)
        self.place(shoff, table)
        phoff = 64 if self.phdrs else 0
        hdr = (b"\x7fELF" + bytes([2, 1, 1, 0]) + bytes(8)
               + struct.pack("<HHIQQQIHHHHHH", self.etype, self.machine, 1, self.entry, phoff, shoff, 0, 64,
                             56 if self.phdrs else 0, len(self.phdrs), 64, len(self.sections), idx))
        self.place(0, hdr)
        for k, p in enumerate(self.phdrs):
            self.place(64 + 56 * k, struct.pack("<IIQQQQQQ", *p))
        return bytes(self.img)

    def layout(self, symtabs: Dict[str, List[Tuple[str, int, int, int, int]]]) -> Dict:
        """What a reader should find: program headers, section headers and symbols."""
        return {"program_headers": [list(p) for p in self.phdrs],
                "section_headers": [{k: s[k] for k in ("name", "type", "flags", "addr", "off", "size", "link", "info", "align", "entsize")}
                                    for s in self.sections[1:]],
                "symtabs": {k: [{"name": n, "info": i, "shndx": x, "value": v, "size": z} for n, i, x, v, z in syms]
                            for k, syms in symtabs.items()}}


PT_LOAD, PT_DYNAMIC, PT_NOTE, PT_GNU_STACK = 1, 2, 4, 0x6474E551
PF_X, PF_W, PF_R = 1, 2, 4


def build_elf_static(item: Dict) -> Tuple[bytes, Dict]:
    base = 0x400000
    msg = item["message"].encode()
    text_off = 0x100
    code_len = 36
    rodata_off = text_off + 0x30
    lea_next = text_off + 17
    code = (b"\xb8\x01\x00\x00\x00" + b"\xbf\x01\x00\x00\x00" + b"\x48\x8d\x35" + struct.pack("<i", rodata_off - lea_next)
            + b"\xba" + struct.pack("<I", len(msg)) + b"\x0f\x05" + b"\xb8\x3c\x00\x00\x00"
            + b"\xbf" + struct.pack("<I", item["exit_code"]) + b"\x0f\x05")
    assert len(code) == code_len
    w = ElfWriter(62, 2)
    w.entry = base + text_off
    t = w.section(".text", "PROGBITS", SHF_A | SHF_X, text_off, code, base + text_off, align_=16)
    r = w.section(".rodata", "PROGBITS", SHF_A, rodata_off, msg, base + rodata_off, align_=1)
    end = rodata_off + len(msg)
    w.phdrs = [(PT_LOAD, PF_R | PF_X, 0, base, base, end, end, 0x1000), (PT_GNU_STACK, PF_R | PF_W, 0, 0, 0, 0, 0, 16)]
    comment = b"file-corpus build_corpus.py (no compiler)\0"
    w.section(".comment", "PROGBITS", SHF_MS, end, comment, align_=1, entsize=1)
    st = Strtab()
    symlist = [("", 0, 0, 0, 0), ("x01.s", 4, 0xFFF1, 0, 0), ("message", 1, r, base + rodata_off, len(msg)),
               ("_start", 0x12, t, base + text_off, code_len)]
    syms = [elf_sym(st.add(n), i, x, v, z) for n, i, x, v, z in symlist]
    soff = align(end + len(comment), 8)
    strtab_idx = len(w.sections) + 1
    w.section(".symtab", "SYMTAB", 0, soff, b"".join(syms), link=strtab_idx, info=3, align_=8, entsize=24)
    w.section(".strtab", "STRTAB", 0, soff + 24 * len(syms), bytes(st.data))
    img = w.finish()
    return img, {"machine": "x86-64", "elf_type": "EXEC", "entry": w.entry, "stdout": item["message"],
                 "exit_code": item["exit_code"], "comment": comment.rstrip(b"\0").decode(), "executable": True,
                 "sections": [s["name"] for s in w.sections[1:]], "segments": ["LOAD", "GNU_STACK"],
                 **w.layout({".symtab": symlist})}


def build_elf_aarch64(item: Dict) -> Tuple[bytes, Dict]:
    base = 0x400000
    code = bytes.fromhex("000080d2") + bytes.fromhex("a80b80d2") + bytes.fromhex("010000d4")
    w = ElfWriter(183, 2)
    w.entry = base + 0x78 + 8
    off = 0x78 + 8
    w.section(".text", "PROGBITS", SHF_A | SHF_X, off, code, base + off, align_=8)
    end = off + len(code)
    w.phdrs = [(PT_LOAD, PF_R | PF_X, 0, base, base, end, end, 0x10000)]
    img = w.finish()
    return img, {"machine": "aarch64", "elf_type": "EXEC", "entry": w.entry, "code": code.hex(), "executable": True,
                 "sections": [s["name"] for s in w.sections[1:]], "segments": ["LOAD"], **w.layout({})}


def build_elf_shared(item: Dict) -> Tuple[bytes, Dict]:
    w = ElfWriter(62, 3)
    nph = 5
    off = 64 + 56 * nph
    dyn = Strtab()
    soname = dyn.add(item["soname"])
    names = [e["name"] for e in item["exports"]]
    for n in names:
        dyn.add(n)
    note_off = align(off, 4)
    note = struct.pack("<III", 4, 20, 3) + b"GNU\0" + bytes(20)
    hash_off = align(note_off + len(note), 8)
    nsyms = 1 + len(names)
    nbucket = 3
    buckets, chains = [0] * nbucket, [0] * nsyms
    for k, n in enumerate(names, 1):
        b = sysv_hash(n.encode()) % nbucket
        chains[k], buckets[b] = buckets[b], k
    hsh = struct.pack(f"<{2 + nbucket + nsyms}I", nbucket, nsyms, *buckets, *chains)
    dynsym_off = align(hash_off + len(hsh), 8)
    dynstr_off = dynsym_off + 24 * nsyms
    text_off = align(dynstr_off + len(dyn.data), 16)
    codes, addrs, pos = [], [], text_off
    for e in item["exports"]:
        c = bytes.fromhex(e["code"])
        addrs.append(pos)
        codes.append(c.ljust(align(len(c), 16), b"\xcc"))
        pos += len(codes[-1])
    text = b"".join(codes)
    rx_end = text_off + len(text)
    dyn_off = align(rx_end, 0x1000)
    symlist = [("", 0, 0, 0, 0)] + [(n, 0x12, 5, a, len(bytes.fromhex(e["code"])))
                                    for n, a, e in zip(names, addrs, item["exports"])]
    syms = [elf_sym(dyn.idx[n], i, x, v, z) for n, i, x, v, z in symlist]
    dynamic = b"".join(struct.pack("<qQ", t, v) for t, v in
                       ((4, hash_off), (5, dynstr_off), (6, dynsym_off), (10, len(dyn.data)), (11, 24),
                        (14, soname), (0, 0)))
    n1 = w.section(".note.gnu.build-id", "NOTE", SHF_A, note_off, note, note_off, align_=4)
    w.section(".hash", "HASH", SHF_A, hash_off, hsh, hash_off, link=3, align_=8, entsize=4)
    w.section(".dynsym", "DYNSYM", SHF_A, dynsym_off, b"".join(syms), dynsym_off, link=4, info=1, align_=8, entsize=24)
    w.section(".dynstr", "STRTAB", SHF_A, dynstr_off, bytes(dyn.data), dynstr_off)
    w.section(".text", "PROGBITS", SHF_A | SHF_X, text_off, text, text_off, align_=16)
    w.section(".dynamic", "DYNAMIC", SHF_A | SHF_W, dyn_off, dynamic, dyn_off, link=4, align_=8, entsize=16)
    assert n1 == 1
    dyn_end = dyn_off + len(dynamic)
    w.phdrs = [(PT_LOAD, PF_R | PF_X, 0, 0, 0, rx_end, rx_end, 0x1000),
               (PT_LOAD, PF_R | PF_W, dyn_off, dyn_off, dyn_off, len(dynamic), len(dynamic), 0x1000),
               (PT_DYNAMIC, PF_R | PF_W, dyn_off, dyn_off, dyn_off, len(dynamic), len(dynamic), 8),
               (PT_NOTE, PF_R, note_off, note_off, note_off, len(note), len(note), 4),
               (PT_GNU_STACK, PF_R | PF_W, 0, 0, 0, 0, 0, 16)]
    img = bytearray(w.finish())
    build_id = hashlib.sha1(bytes(img)).digest()
    img[note_off + 16:note_off + 36] = build_id
    return bytes(img), {"machine": "x86-64", "elf_type": "DYN", "soname": item["soname"], "build_id": build_id.hex(),
                        "exports": [{"name": e["name"], "value": a, "returns": e["returns"]}
                                    for e, a in zip(item["exports"], addrs)],
                        "hash_buckets": nbucket, "sections": [s["name"] for s in w.sections[1:]],
                        "segments": ["LOAD", "LOAD", "DYNAMIC", "NOTE", "GNU_STACK"], **w.layout({".dynsym": symlist})}


def build_kmod(item: Dict, certs: Certs) -> Tuple[bytes, Dict]:
    w = ElfWriter(62, 1)
    text = b"\x31\xc0\xc3\xc3"  # init_module: xor eax, eax; ret / cleanup_module: ret
    modinfo = b"".join(f"{k}={v}".encode() + b"\0" for k, v in item["modinfo"])
    this_module = bytearray(0x380)
    this_module[0x18:0x18 + len(b"corpus_test")] = b"corpus_test"
    off = 64
    w.section(".text", "PROGBITS", SHF_A | SHF_X, off, text, align_=16)
    mi_off = align(off + len(text), 8)
    w.section(".modinfo", "PROGBITS", SHF_A, mi_off, modinfo, align_=8)
    tm_off = align(mi_off + len(modinfo), 64)
    w.section(".gnu.linkonce.this_module", "PROGBITS", SHF_A | SHF_W, tm_off, bytes(this_module), align_=64)
    st = Strtab()
    symlist = [("", 0, 0, 0, 0)] + [("", 3, k, 0, 0) for k in (1, 2, 3)] + [
        ("init_module", 0x12, 1, 0, 3), ("cleanup_module", 0x12, 1, 3, 1), ("__this_module", 0x11, 3, 0, len(this_module))]
    syms = [elf_sym(st.add(n), i, x, v, z) for n, i, x, v, z in symlist]
    relocs = [(0x138, 4), (0x348, 5)]  # this_module.init and .exit (offsets as in a 6.6 x86-64 struct module)
    rela = b"".join(struct.pack("<QQq", o, (s << 32) | 1, 0) for o, s in relocs)
    rela_off = align(tm_off + len(this_module), 8)
    w.section(".rela.gnu.linkonce.this_module", "RELA", SHF_INFO, rela_off, rela, link=5, info=3, align_=8, entsize=24)
    sym_off = rela_off + len(rela)
    w.section(".symtab", "SYMTAB", 0, sym_off, b"".join(syms), link=6, info=4, align_=8, entsize=24)
    w.section(".strtab", "STRTAB", 0, sym_off + len(b"".join(syms)), bytes(st.data))
    module = w.finish()
    sig = signed_data(certs, item["signer"], "data", None, None, [], module)
    trailer = struct.pack(">BBBBB3xI", 0, 0, 2, 0, 0, len(sig)) + b"~Module signature appended~\n"
    return module + sig + trailer, {
        "machine": "x86-64", "elf_type": "REL", "modinfo": item["modinfo"], "unsigned_bytes": len(module),
        "unsigned_sha256": sha256(module), "signature": {"bytes": len(sig), "id_type": "PKEY_ID_PKCS7",
                                                         "signer": item["signer"], "hash": "sha256",
                                                         "signed_attributes": False, "certificates": 0},
        "symbols": ["init_module", "cleanup_module", "__this_module"],
        "relocations": [{"offset": o, "symbol": ["init_module", "cleanup_module"][k], "type": "R_X86_64_64"}
                        for k, (o, _) in enumerate(relocs)],
        "sections": [s["name"] for s in w.sections[1:]], **w.layout({".symtab": symlist})}


# ================================================================ PE/COFF (Microsoft PE format) and Authenticode

DOS_STUB = (bytes.fromhex("0e1fba0e00b409cd21b8014ccd21") + b"This program cannot be run in DOS mode.\r\r\n$")
SCN_CODE, SCN_IDATA, SCN_EXEC, SCN_READ, SCN_WRITE, SCN_DISCARD = 0x20, 0x40, 0x20000000, 0x40000000, 0x80000000, 0x02000000
TIMESTAMP = T0


def pe_checksum(data: bytes, cs_off: int) -> int:
    buf = data[:cs_off] + b"\0\0\0\0" + data[cs_off + 4:]
    if len(buf) % 2:
        buf += b"\0"
    s = 0
    for (w,) in struct.iter_unpack("<H", buf):
        s += w
        s = (s & 0xFFFF) + (s >> 16)
    s = (s & 0xFFFF) + (s >> 16)
    return (s + len(data)) & 0xFFFFFFFF


def build_pe(plus: bool, machine: int, chars: int, subsystem: int, dllchars: int, image_base: int, entry: int,
             sections: List[Tuple[str, int, bytes, int]], dirs: Dict[int, Tuple[int, int]]) -> Tuple[bytearray, Dict]:
    """sections: (name, rva, data, characteristics); RVAs are page-aligned and chosen by the caller."""
    opt_size = 240 if plus else 224
    hdr_end = 0x80 + 4 + 20 + opt_size + 40 * len(sections)
    size_headers = align(hdr_end, 0x200)
    raw, table, fo = bytearray(), bytearray(), size_headers
    code = init = 0
    for nm, rva, data, ch in sections:
        rsize = align(len(data), 0x200)
        table += struct.pack("<8sIIIIIIHHI", nm.encode(), len(data), rva, rsize, fo, 0, 0, 0, 0, ch)
        raw += data.ljust(rsize, b"\0")
        fo += rsize
        if ch & SCN_CODE:
            code += rsize
        else:
            init += rsize
    last = sections[-1]
    size_image = align(last[1] + len(last[2]), 0x1000)
    text_rva = sections[0][1]
    data_rva = next((r for n, r, _, c in sections if not c & SCN_CODE), 0)
    dd = b"".join(struct.pack("<II", *dirs.get(k, (0, 0))) for k in range(16))
    if plus:
        opt = struct.pack("<HBBIIIIIQIIHHHHHHIIIIHHQQQQII", 0x20B, 14, 0, code, init, 0, entry, text_rva, image_base,
                          0x1000, 0x200, 6, 0, 0, 0, 6, 0, 0, size_image, size_headers, 0, subsystem, dllchars,
                          0x100000, 0x1000, 0x100000, 0x1000, 0, 16) + dd
    else:
        opt = struct.pack("<HBBIIIIIIIIIHHHHHHIIIIHHIIIIII", 0x10B, 14, 0, code, init, 0, entry, text_rva, data_rva,
                          image_base, 0x1000, 0x200, 6, 0, 0, 0, 6, 0, 0, size_image, size_headers, 0, subsystem,
                          dllchars, 0x100000, 0x1000, 0x100000, 0x1000, 0, 16) + dd
    assert len(opt) == opt_size
    dos = bytearray(0x80)
    dos[0:2] = b"MZ"
    for off, v in ((2, 0x90), (4, 3), (8, 4), (12, 0xFFFF), (16, 0xB8), (24, 0x40)):  # as link.exe writes
        struct.pack_into("<H", dos, off, v)
    struct.pack_into("<I", dos, 0x3C, 0x80)
    dos[0x40:0x40 + len(DOS_STUB)] = DOS_STUB
    coff = struct.pack("<HHIIIHH", machine, len(sections), TIMESTAMP, 0, 0, opt_size, chars)
    img = bytearray(dos + b"PE\0\0" + coff + opt + table)
    img += bytes(size_headers - len(img))
    img += raw
    cs_off = 0x80 + 4 + 20 + 64
    sec_dir_off = 0x80 + 4 + 20 + (112 if plus else 96) + 8 * 4
    info = {"pe32_plus": plus, "machine": machine, "characteristics": chars, "subsystem": subsystem,
            "dll_characteristics": dllchars, "image_base": image_base, "entry_rva": entry, "size_of_image": size_image,
            "size_of_headers": size_headers, "timestamp": TIMESTAMP,
            "sections": [{"name": n, "rva": r, "virtual_size": len(d), "characteristics": c, "sha256": sha256(d)}
                         for n, r, d, c in sections]}
    return img, {"info": info, "cs_off": cs_off, "sec_dir_off": sec_dir_off}


def finish_checksum(img: bytearray, cs_off: int, info: Dict) -> bytes:
    cs = pe_checksum(bytes(img), cs_off)
    img[cs_off:cs_off + 4] = struct.pack("<I", cs)
    info["checksum"] = cs
    return bytes(img)


def build_pe_exe(item: Dict) -> Tuple[bytes, Dict]:
    base, TEXT, RDATA = 0x140000000, 0x1000, 0x2000
    dll, funcs = next(iter(item["imports"].items()))
    msg = b"hello from the binary-edge corpus\r\n"
    # .rdata: IAT, import descriptors, ILT, hint/name entries, DLL name, message
    iat = RDATA
    n = len(funcs)
    desc = iat + 8 * (n + 1)
    ilt = desc + 20 * 2
    hn = ilt + 8 * (n + 1)
    hint_names, rvas = bytearray(), []
    for f in funcs:
        rvas.append(hn + len(hint_names))
        e = struct.pack("<H", 0) + f.encode() + b"\0"
        hint_names += e + (b"\0" if len(e) % 2 else b"")
    name_rva = hn + len(hint_names)
    msg_rva = align(name_rva + len(dll) + 1, 8)
    thunks = b"".join(struct.pack("<Q", r) for r in rvas) + bytes(8)
    rdata = (thunks + struct.pack("<IIIII", ilt, 0, 0, name_rva, iat) + bytes(20) + thunks + hint_names
             + dll.encode() + b"\0")
    rdata = rdata.ljust(msg_rva - RDATA, b"\0") + msg
    slot = {f: iat + 8 * k for k, f in enumerate(funcs)}

    def rel(at: int, target: int) -> bytes:  # rel32 from the end of a 4-byte field at RVA `at`
        return struct.pack("<i", target - (at + 4))

    t = bytearray(b"\x48\x83\xec\x38" + b"\xb9\xf5\xff\xff\xff")
    t += b"\xff\x15" + rel(TEXT + len(t) + 2, slot["GetStdHandle"])
    t += b"\x48\x89\xc1"
    t += b"\x48\x8d\x15" + rel(TEXT + len(t) + 3, msg_rva)
    t += b"\x41\xb8" + struct.pack("<I", len(msg)) + b"\x4c\x8d\x4c\x24\x28" + b"\x48\xc7\x44\x24\x20\x00\x00\x00\x00"
    t += b"\xff\x15" + rel(TEXT + len(t) + 2, slot["WriteFile"])
    t += b"\x31\xc9"
    t += b"\xff\x15" + rel(TEXT + len(t) + 2, slot["ExitProcess"])
    t += b"\xcc"
    secs = [(".text", TEXT, bytes(t), SCN_CODE | SCN_EXEC | SCN_READ), (".rdata", RDATA, rdata, SCN_IDATA | SCN_READ)]
    img, m = build_pe(True, 0x8664, 0x22, 3, 0x8160, base, TEXT, secs, {1: (desc, 40), 12: (iat, 8 * (n + 1))})
    out = finish_checksum(img, m["cs_off"], m["info"])
    return out, {**m["info"], "imports": {dll: funcs}, "iat_rva": iat, "message": msg.decode()}


def build_pe_dll(item: Dict) -> Tuple[bytes, Dict]:
    base, TEXT, RDATA, RELOC = 0x10000000, 0x1000, 0x2000, 0x3000
    version_str = b"corpus_plugin 1.0\0"
    # .text: DllMain 0x1000, add 0x1010, version 0x1020 (returns an absolute pointer), ordinal 3 at 0x1030
    ver_va = base + RDATA + 0x200
    text = bytearray(0x40)
    text[0x00:0x08] = bytes.fromhex("b801000000c20c00")
    text[0x10:0x19] = bytes.fromhex("8b44240403442408c3")
    text[0x20:0x26] = b"\xb8" + struct.pack("<I", ver_va) + b"\xc3"
    text[0x30:0x33] = bytes.fromhex("31c0c3")
    funcs = {"add": TEXT + 0x10, "version": TEXT + 0x20, "#3": TEXT + 0x30}
    dll_name = b"corpus_plugin.dll\0"
    exports = item["exports"]  # add, version, #3, GetTicks=KERNEL32.GetTickCount
    nfunc = len(exports)
    named = sorted([(e.split("=")[0], k) for k, e in enumerate(exports) if not e.startswith("#")], key=lambda x: x[0].encode())
    ed = RDATA
    aof = ed + 40
    aon = aof + 4 * nfunc
    aoo = aon + 4 * len(named)
    strings = aoo + 2 * len(named)
    blob, str_rva = bytearray(), {}
    for s in [dll_name.decode().rstrip("\0")] + [n for n, _ in named] + [e.split("=")[1] for e in exports if "=" in e]:
        str_rva[s] = strings + len(blob)
        blob += s.encode() + b"\0"
    ed_size = strings + len(blob) - ed
    addrs = []
    for e in exports:
        addrs.append(str_rva[e.split("=")[1]] if "=" in e else funcs[e])
    rd = (struct.pack("<IIHHIIIIIII", 0, TIMESTAMP, 0, 0, str_rva["corpus_plugin.dll"], 1, nfunc, len(named), aof, aon, aoo)
          + b"".join(struct.pack("<I", a) for a in addrs) + b"".join(struct.pack("<I", str_rva[n]) for n, _ in named)
          + b"".join(struct.pack("<H", k) for _, k in named) + blob)
    rd = rd.ljust(0x200, b"\0") + version_str
    reloc = struct.pack("<IIHH", TEXT, 12, (3 << 12) | 0x021, 0)
    secs = [(".text", TEXT, bytes(text), SCN_CODE | SCN_EXEC | SCN_READ), (".rdata", RDATA, rd, SCN_IDATA | SCN_READ),
            (".reloc", RELOC, reloc, SCN_IDATA | SCN_READ | SCN_DISCARD)]
    img, m = build_pe(False, 0x14C, 0x2102, 2, 0x0140, base, TEXT, secs, {0: (ed, ed_size), 5: (RELOC, len(reloc))})
    out = finish_checksum(img, m["cs_off"], m["info"])
    ex = []
    for k, e in enumerate(exports):
        d = {"ordinal": k + 1, "name": None if e.startswith("#") else e.split("=")[0]}
        if "=" in e:
            d["forwarder"] = e.split("=")[1]
        else:
            d["rva"] = funcs[e]
        ex.append(d)
    return out, {**m["info"], "dll_name": "corpus_plugin.dll", "ordinal_base": 1, "exports": ex,
                 "relocations": [{"rva": TEXT + 0x21, "type": "HIGHLOW", "points_to": ver_va}],
                 "version_string": version_str.rstrip(b"\0").decode()}


def authenticode_digest(img: bytes, cs_off: int, sec_dir_off: int, cert_off: int) -> bytes:
    return hashlib.sha256(img[:cs_off] + img[cs_off + 4:sec_dir_off] + img[sec_dir_off + 8:cert_off]).digest()


def build_pe_efi(item: Dict, certs: Certs) -> Tuple[bytes, Dict]:
    base, TEXT, DATA, RELOC = 0x140000000, 0x1000, 0x2000, 0x3000
    text = bytes.fromhex("31c0c3")  # efi_main: return EFI_SUCCESS
    label = b"TitaniumOS corpus EFI app (TEST, does nothing)\0"
    data = struct.pack("<Q", base + DATA + 0x10).ljust(0x10, b"\0") + label
    reloc = struct.pack("<IIHH", DATA, 12, (10 << 12) | 0x000, 0)
    secs = [(".text", TEXT, text, SCN_CODE | SCN_EXEC | SCN_READ),
            (".data", DATA, data, SCN_IDATA | SCN_READ | SCN_WRITE),
            (".reloc", RELOC, reloc, SCN_IDATA | SCN_READ | SCN_DISCARD)]
    img, m = build_pe(True, 0x8664, 0x22, 10, 0x0160, base, TEXT, secs, {5: (RELOC, len(reloc))})
    cert_off = len(img)
    assert cert_off % 8 == 0
    # Authenticode: the digest leaves out the checksum, the certificate table entry and the table itself
    # (the checksum is set last, so it is zero while hashing; the digest never covers it anyway)
    struct.pack_into("<II", img, m["sec_dir_off"], cert_off, 0)
    digest = authenticode_digest(bytes(img), m["cs_off"], m["sec_dir_off"], cert_off)
    obsolete = "<<<Obsolete>>>".encode("utf-16-be")
    spc = seq(seq(oid(OID["spcPeImageData"]), seq(bitstring(b""), ctx(0, ctx(2, tlv(0x80, obsolete))))),
              seq(ALG_SHA256, octets(digest)))
    inner = der_body(spc)  # Authenticode hashes the content of the SEQUENCE, not its tag and length
    attrs = [attr("contentType", oid(OID["spcIndirectData"])),
             attr("spcSpOpusInfo", seq()),
             attr("spcStatementType", seq(oid(OID["individualCodeSigning"]))),
             attr("messageDigest", octets(hashlib.sha256(inner).digest()))]
    sd = signed_data(certs, item["signer"], "spcIndirectData", spc, attrs, ["leaf", "root"], b"")
    wc_len = align(8 + len(sd), 8)
    wc = struct.pack("<IHH", wc_len, 0x0200, 0x0002) + sd
    wc = wc.ljust(wc_len, b"\0")
    struct.pack_into("<II", img, m["sec_dir_off"], cert_off, wc_len)
    img += wc
    out = finish_checksum(img, m["cs_off"], m["info"])
    return out, {**m["info"], "relocations": [{"rva": DATA, "type": "DIR64", "points_to": base + DATA + 0x10}],
                 "label": label.rstrip(b"\0").decode(),
                 "authenticode": {"digest_algorithm": "sha256", "pe_digest": digest.hex(), "cert_table_offset": cert_off,
                                  "cert_table_size": wc_len, "win_certificate_revision": 0x0200,
                                  "win_certificate_type": "PKCS_SIGNED_DATA", "signer": item["signer"],
                                  "certificates": ["leaf", "root"],
                                  "signed_attributes": ["contentType", "spcSpOpusInfo", "spcStatementType",
                                                        "messageDigest"]}}


# ================================================================ minisign and signify

def b64line(b: bytes) -> bytes:
    return base64.b64encode(b) + b"\n"


def build_minisign(item: Dict, content: bytes) -> Tuple[Dict[str, bytes], Dict]:
    k = SPEC["keys"]["minisign"]
    key = Ed25519Key(k["seed"])
    key_id = bytes.fromhex(k["key_id"])[::-1]  # stored little-endian; shown big-endian in comments
    pub = (f"untrusted comment: minisign public key {k['key_id'].upper()}\n".encode()
           + b64line(b"Ed" + key_id + key.public))
    if item["prehashed"]:
        alg, msg = b"ED", hashlib.blake2b(content, digest_size=64).digest()
    else:
        alg, msg = b"Ed", content
    sig = key.sign(msg)
    tc = item["trusted_comment"].encode()
    global_sig = key.sign(sig + tc)
    out = (b"untrusted comment: signature from minisign secret key\n" + b64line(alg + key_id + sig)
           + b"trusted comment: " + tc + b"\n" + b64line(global_sig))
    return {item["file"]: out, item["pubkey_file"]: pub}, {
        "algorithm": alg.decode(), "key_id": k["key_id"], "public_key": key.public.hex(), "signed_file": item["content_file"],
        "trusted_comment": item["trusted_comment"], "pubkey_file": item["pubkey_file"],
        "untrusted_comments": [out.split(b"\n")[0].decode(), pub.split(b"\n")[0].decode()]}


def build_signify(item: Dict, content: bytes) -> Tuple[Dict[str, bytes], Dict]:
    k = SPEC["keys"]["signify"]
    key = Ed25519Key(k["seed"])
    num = bytes.fromhex(k["key_num"])
    pub = b"untrusted comment: file-corpus TEST signify public key (NOT TRUSTED)\n" + b64line(b"Ed" + num + key.public)
    sig = (b"untrusted comment: verify with s03-signify.pub\n" + b64line(b"Ed" + num + key.sign(content)))
    return {item["file"]: sig, item["pubkey_file"]: pub}, {
        "algorithm": "Ed", "key_num": k["key_num"], "public_key": key.public.hex(), "signed_file": item["content_file"],
        "pubkey_file": item["pubkey_file"], "untrusted_comments": [sig.split(b"\n")[0].decode(), pub.split(b"\n")[0].decode()]}


# ================================================================ main

def cert_info(certs: Certs, cid: str) -> Dict:
    c = SPEC["certs"][cid]
    return {"cert": cid, "serial": c["serial"], "subject": c["subject"], "issuer": SPEC["certs"][c["issuer"]]["subject"],
            "not_before": c["not_before"], "not_after": c["not_after"], "ca": c["ca"], "key_usage": c["key_usage"],
            "eku": c["eku"], "subject_key_id": certs.ski[cid].hex(), "rsa_bits": certs.keys[c["key"]].n.bit_length(),
            "rsa_modulus_sha256": sha256(certs.keys[c["key"]].n.to_bytes(256, "big")), "der_sha256": sha256(certs.der[cid])}


def main() -> None:
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    certs = Certs()
    items: List[Dict] = []
    payload = SPEC["payload"].encode()

    def add(item: Dict, files: Dict[str, bytes], details: Dict) -> None:
        for rel, data in files.items():
            write(rel, data)
            os.chmod(os.path.join(OUT, rel), 0o755 if details.get("executable") else 0o644)
        main_data = files[item["file"]]
        items.append({"id": item["id"], "kind": item["kind"], "file": item["file"], "covers": item["covers"],
                      "bytes": len(main_data), "sha256": sha256(main_data),
                      "other_files": {r: {"bytes": len(d), "sha256": sha256(d)} for r, d in files.items()
                                      if r != item["file"]}, **details})

    for it in SPEC["items"]:
        b = it["build"]
        if b == "elf_static":
            data, det = build_elf_static(it)
        elif b == "elf_shared":
            data, det = build_elf_shared(it)
        elif b == "elf_aarch64":
            data, det = build_elf_aarch64(it)
        elif b == "kmod":
            data, det = build_kmod(it, certs)
        elif b == "pe_exe":
            data, det = build_pe_exe(it)
        elif b == "pe_dll":
            data, det = build_pe_dll(it)
        elif b == "pe_efi":
            data, det = build_pe_efi(it, certs)
        elif b == "cert_der":
            data, det = certs.der[it["cert"]], cert_info(certs, it["cert"])
        elif b == "cert_pem":
            data, det = pem("CERTIFICATE", certs.der[it["cert"]]), cert_info(certs, it["cert"])
        elif b == "bundle":
            data = (b"# file-corpus TEST certificates: NOT TRUSTED, never add them to a trust store\n"
                    b"# File Corpus TEST Code Signing (NOT TRUSTED), CRLF line ends, 76 columns\r\n"
                    + pem("CERTIFICATE", certs.der["leaf"], 76, "\r\n")
                    + b"\n# File Corpus TEST Root CA (NOT TRUSTED)\n" + pem("CERTIFICATE", certs.der["root"]))
            det = {"certificates": ["leaf", "root"], "text_lines": [l.decode() for l in data.splitlines()
                                                                    if not l.startswith(b"-----") and (l.startswith(b"#") or not l)]}
        elif b == "p7b":
            data = seq(oid(OID["signedData"]), ctx(0, seq(integer(1), der_set(), seq(oid(OID["data"])),
                                                          ctx(0, certs.der["leaf"] + certs.der["root"]), der_set())))
            det = {"certificates": ["leaf", "root"], "signers": 0}
        elif b == "cms_detached":
            content = (b"TitaniumOS 2026.1 release notes (corpus sample)\r\n"
                       b"Signed with a TEST certificate: the signature proves nothing.\r\n")
            attrs = [attr("contentType", oid(OID["data"])), attr("signingTime", utctime(T0)),
                     attr("messageDigest", octets(hashlib.sha256(content).digest()))]
            data = signed_data(certs, it["signer"], "data", None, attrs, ["leaf"], content)
            add(it, {it["file"]: data, it["content_file"]: content},
                {"signer": it["signer"], "content_file": it["content_file"], "content_sha256": sha256(content),
                 "signing_time": T0, "certificates": ["leaf"], "detached": True})
            continue
        elif b == "p12":
            data, det = build_p12(certs, it)
        elif b in ("minisign", "signify"):
            files, det = (build_minisign if b == "minisign" else build_signify)(it, payload)
            files[it["content_file"]] = payload
            add(it, files, det)
            continue
        else:
            raise ValueError(b)
        add(it, {it["file"]: data}, det)
    by_kind: Dict[str, int] = {}
    for it in items:
        by_kind[it["kind"]] = by_kind.get(it["kind"], 0) + 1
    manifest = {"corpus": "binary-edge (executables, certificates, signatures; spec-built, TEST keys only)",
                "item_count": len(items), "by_kind": dict(sorted(by_kind.items())),
                "test_keys_warning": "every key here is derived from a public seed in source/make_sources.py",
                "items": items}
    with open(os.path.join(ROOT, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"wrote {len(items)} items")


if __name__ == "__main__":
    main()
