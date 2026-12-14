#!/usr/bin/env python3
"""
verify_corpus.py: read every file of the binary-edge corpus back with readers written here from the
specifications, sharing no code with build_corpus.py, and compare what they find with manifest.json.

Usage:  python3 verify_corpus.py     (Python 3.12+, standard library only; prints ALL OK)

Readers: ELF (headers, program and section headers, symbols, DT_HASH lookups, relocations, notes),
the kernel module signature trailer, PE/COFF (headers, checksum, imports, exports and forwarders, base
relocations), Authenticode (the PE digest, SpcIndirectDataContent, signed attributes), DER, X.509,
CMS SignedData, PKCS#12 (with its MAC), RSA PKCS#1 v1.5 verification, Ed25519 verification (RFC 8032
section 5.1.7), minisign and signify. Every signature is checked against the certificate or public
key file that ships beside it, and every certificate against its issuer.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import json
import os
import struct
import sys
from typing import Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
FAILS: List[str] = []


class Bad(Exception):
    pass


def check(cond: object, what: str) -> None:
    if not cond:
        raise Bad(what)


def read(rel: str) -> bytes:
    with open(os.path.join(HERE, "formats", rel), "rb") as f:
        return f.read()


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# ================================================================ DER

class Node:
    def __init__(self, data: bytes, pos: int) -> None:
        self.tag = data[pos]
        check(self.tag & 0x1F != 0x1F, "high tag numbers not expected")
        n = data[pos + 1]
        p = pos + 2
        if n & 0x80:
            k = n & 0x7F
            check(0 < k <= 4 and data[p] != 0, "DER length form")
            n = int.from_bytes(data[p:p + k], "big")
            check(n >= 0x80, "DER: long form for a short length")
            p += k
        self.hdr = data[pos:p]
        self.body = data[p:p + n]
        check(len(self.body) == n, "DER: value runs past its parent")
        self.raw = data[pos:p + n]
        self.end = p + n

    def kids(self) -> List["Node"]:
        check(self.tag & 0x20, "not a constructed value")
        out, p = [], 0
        while p < len(self.body):
            k = Node(self.body, p)
            check(k.end > p, "DER element made no progress")
            out.append(k)
            p = k.end
        return out

    def int(self) -> int:
        check(self.tag == 0x02 and self.body and not (len(self.body) > 1 and self.body[0] == 0 and self.body[1] < 0x80),
              "DER INTEGER")
        return int.from_bytes(self.body, "big", signed=True)

    def oid(self) -> str:
        check(self.tag == 0x06, "OID expected")
        b = self.body
        parts = [b[0] // 40, b[0] % 40]
        v = 0
        for c in b[1:]:
            v = (v << 7) | (c & 0x7F)
            if not c & 0x80:
                parts.append(v)
                v = 0
        return ".".join(map(str, parts))


def der(data: bytes) -> Node:
    n = Node(data, 0)
    check(n.end == len(data), "bytes after the DER value")
    return n


def S(n: Node) -> List[Node]:
    """The children of a SEQUENCE."""
    check(n.tag == 0x30, "SEQUENCE expected")
    return n.kids()


def alg_is(n: Node, name: str, params: bool = True) -> bool:
    k = S(n)
    return oname(k[0]) == name and (k[1:] == [] if not params else len(k) == 2 and k[1].raw == b"\x05\x00")


def check_set_order(node: Node, what: str) -> None:
    raws = [k.raw for k in node.kids()]
    check(raws == sorted(raws), f"{what}: DER SET OF not in sorted order")


OIDS = {
    "1.2.840.113549.1.1.1": "rsaEncryption", "1.2.840.113549.1.1.11": "sha256WithRSAEncryption",
    "2.16.840.1.101.3.4.2.1": "sha256", "1.2.840.113549.1.7.1": "data", "1.2.840.113549.1.7.2": "signedData",
    "1.2.840.113549.1.9.3": "contentType", "1.2.840.113549.1.9.4": "messageDigest",
    "1.2.840.113549.1.9.5": "signingTime", "1.2.840.113549.1.9.20": "friendlyName",
    "1.2.840.113549.1.9.21": "localKeyID", "1.2.840.113549.1.9.22.1": "x509Certificate",
    "1.2.840.113549.1.12.10.1.1": "keyBag", "1.2.840.113549.1.12.10.1.3": "certBag",
    "2.5.4.6": "C", "2.5.4.10": "O", "2.5.4.11": "OU", "2.5.4.3": "CN",
    "2.5.29.14": "subjectKeyIdentifier", "2.5.29.15": "keyUsage", "2.5.29.19": "basicConstraints",
    "2.5.29.37": "extKeyUsage", "2.5.29.35": "authorityKeyIdentifier", "1.3.6.1.5.5.7.3.3": "codeSigning",
    "1.3.6.1.4.1.311.2.1.4": "spcIndirectData", "1.3.6.1.4.1.311.2.1.15": "spcPeImageData",
    "1.3.6.1.4.1.311.2.1.11": "spcStatementType", "1.3.6.1.4.1.311.2.1.12": "spcSpOpusInfo",
    "1.3.6.1.4.1.311.2.1.21": "individualCodeSigning",
}


def oname(n: Node) -> str:
    return OIDS.get(n.oid(), n.oid())


def gentime(n: Node) -> int:
    check(n.tag == 0x17 and len(n.body) == 13 and n.body.endswith(b"Z"), "UTCTime")
    t = datetime.datetime.strptime(n.body.decode(), "%y%m%d%H%M%SZ").replace(tzinfo=datetime.timezone.utc)
    return int(t.timestamp())


# ================================================================ RSA and X.509

def rsa_verify(n: int, e: int, sig: bytes, message: bytes) -> bool:
    k = (n.bit_length() + 7) // 8
    if len(sig) != k:
        return False
    em = pow(int.from_bytes(sig, "big"), e, n).to_bytes(k, "big")
    want_tail = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(message).digest()
    pad = k - 3 - len(want_tail)
    if pad < 8:
        return False
    return hmac.compare_digest(em, b"\x00\x01" + b"\xff" * pad + b"\x00" + want_tail)


class Cert:
    def __init__(self, data: bytes) -> None:
        self.raw = data
        top = S(der(data))
        check(len(top) == 3, "Certificate")
        self.tbs = top[0]
        check(alg_is(top[1], "sha256WithRSAEncryption"), "signature algorithm")
        check(top[2].tag == 0x03 and top[2].body[0] == 0, "signature BIT STRING")
        self.sig = top[2].body[1:]
        f = S(self.tbs)
        check(f[0].tag == 0xA0 and f[0].kids()[0].int() == 2, "X.509 v3")
        self.serial = f[1].int()
        check(f[2].raw == top[1].raw, "inner and outer signature algorithms")
        self.issuer, self.subject = self.name(f[3]), self.name(f[5])
        self.issuer_raw = f[3].raw
        nb, na = S(f[4])
        self.not_before, self.not_after = gentime(nb), gentime(na)
        alg, bits = S(f[6])
        check(alg_is(alg, "rsaEncryption") and bits.tag == 0x03 and bits.body[0] == 0, "RSA public key")
        n_, e_ = S(der(bits.body[1:]))
        self.n, self.e = n_.int(), e_.int()
        self.pub_der = bits.body[1:]
        self.ext: Dict[str, Tuple[bool, Node]] = {}
        if len(f) > 7:
            check(f[7].tag == 0xA3, "extensions tag")
            for x in f[7].kids()[0].kids():
                parts = x.kids()
                crit = len(parts) == 3 and parts[1].raw == b"\x01\x01\xff"
                check(len(parts) == 2 or crit, "an explicit critical FALSE is not DER")
                self.ext[oname(parts[0])] = (crit, der(parts[-1].body))

    @staticmethod
    def name(n: Node) -> List[List[str]]:
        out = []
        for rdn in n.kids():
            check(rdn.tag == 0x31 and len(rdn.kids()) == 1, "one attribute per RDN")
            k, v = rdn.kids()[0].kids()
            check(v.tag in (0x0C, 0x13), "PrintableString or UTF8String")
            if v.tag == 0x13:
                check(all(c.isalnum() or c in " '()+,-./:=?" for c in v.body.decode("ascii")), "PrintableString chars")
            out.append([oname(k), v.body.decode("utf-8")])
        return out

    def signed_by(self, issuer: "Cert") -> bool:
        return rsa_verify(issuer.n, issuer.e, self.sig, self.tbs.raw)


def verify_cert(it: Dict, c: Cert, certs: Dict[str, Cert]) -> None:
    check(sha(c.raw) == it["der_sha256"], "DER bytes")
    check(c.serial == it["serial"] and c.subject == it["subject"] and c.issuer == it["issuer"], "serial and names")
    check((c.not_before, c.not_after) == (it["not_before"], it["not_after"]), "validity")
    check(c.n.bit_length() == it["rsa_bits"] and c.e == 65537 and sha(c.n.to_bytes(256, "big")) == it["rsa_modulus_sha256"],
          "public key")
    crit, bc = c.ext["basicConstraints"]
    check(crit and (bc.kids()[0].raw == b"\x01\x01\xff" if it["ca"] else not bc.body), "basicConstraints")
    crit, ku = c.ext["keyUsage"]
    names = ["digitalSignature", "nonRepudiation", "keyEncipherment", "dataEncipherment", "keyAgreement",
             "keyCertSign", "cRLSign"]
    bits = ku.body[1] if len(ku.body) > 1 else 0
    used = [n for k, n in enumerate(names) if bits & (0x80 >> k)]
    check(crit and used == it["key_usage"] and ku.body[0] == (bits & -bits).bit_length() - 1, "keyUsage (DER unused bits)")
    if it["eku"]:
        check([oname(x) for x in c.ext["extKeyUsage"][1].kids()] == it["eku"], "extKeyUsage")
    ski = c.ext["subjectKeyIdentifier"][1]
    check(ski.tag == 0x04 and ski.body == hashlib.sha1(c.pub_der).digest() and ski.body.hex() == it["subject_key_id"],
          "subjectKeyIdentifier (RFC 5280 method 1)")
    issuer = certs[it["cert"] if it["subject"] == it["issuer"] else "root"]
    if it["subject"] != it["issuer"]:
        aki = c.ext["authorityKeyIdentifier"][1].kids()[0]
        check(aki.tag == 0x80 and aki.body == issuer.ext["subjectKeyIdentifier"][1].body, "authorityKeyIdentifier")
    check(c.signed_by(issuer), "certificate signature")


# ================================================================ CMS SignedData

class SignedData:
    def __init__(self, data: bytes) -> None:
        ci = S(der(data))
        check(oname(ci[0]) == "signedData" and ci[1].tag == 0xA0, "ContentInfo")
        f = S(ci[1].kids()[0])
        self.version = f[0].int()
        check(f[1].tag == 0x31 and all(alg_is(a, "sha256") for a in f[1].kids()), "digest algorithms")
        self.digest_algs = [oname(a.kids()[0]) for a in f[1].kids()]
        eci = S(f[2])
        self.content_type = oname(eci[0])
        self.econtent = eci[1].kids()[0] if len(eci) > 1 else None
        self.certs: List[Cert] = []
        k = 3
        if k < len(f) and f[k].tag == 0xA0:
            self.certs_node = f[k]
            self.certs = [Cert(x.raw) for x in f[k].kids()]
            k += 1
        check(f[k].tag == 0x31, "signerInfos")
        self.signers = f[k].kids()
        check(k + 1 == len(f), "unexpected fields in SignedData")

    def signer(self, signer_cert: Cert, message: Optional[bytes]) -> Dict[str, Node]:
        """Check the one SignerInfo against signer_cert; return its signed attributes by name."""
        check(len(self.signers) == 1, "one signer")
        f = S(self.signers[0])
        check(f[0].int() == 1, "SignerInfo version 1 (issuer and serial)")
        iss, ser = S(f[1])
        check(iss.raw == signer_cert.issuer_raw and ser.int() == signer_cert.serial, "signer identifier")
        check(alg_is(f[2], "sha256"), "digest algorithm")
        attrs: Dict[str, Node] = {}
        k = 3
        if f[k].tag == 0xA0:
            check_set_order(f[k], "signed attributes")
            for a in f[k].kids():
                t, vals = a.kids()
                check(len(vals.kids()) == 1, "one value per attribute")
                attrs[oname(t)] = vals.kids()[0]
            covered = b"\x31" + f[k].raw[1:]
            k += 1
        else:
            covered = message
        check(alg_is(f[k], "rsaEncryption"), "signature algorithm")
        check(f[k + 1].tag == 0x04, "signature")
        check(rsa_verify(signer_cert.n, signer_cert.e, f[k + 1].body, covered), "RSA signature")
        check(k + 2 == len(f), "unsigned attributes not expected")
        return attrs


# ================================================================ PKCS#12

def pkcs12_mac_key(password: str, salt: bytes, iters: int) -> bytes:
    """RFC 7292 B.2, ID 3 (MAC), SHA-256: one 32-byte block is enough for HMAC-SHA256."""
    v = 64
    pw = b"".join(struct.pack(">H", ord(c)) for c in password) + b"\0\0"

    def fill(s: bytes) -> bytes:
        if not s:
            return b""
        n = v * -(-len(s) // v)
        return (s * (n // len(s) + 1))[:n]

    a = b"\x03" * v + fill(salt) + fill(pw)
    for _ in range(iters):
        a = hashlib.sha256(a).digest()
    return a


def verify_p12(it: Dict, certs: Dict[str, Cert]) -> None:
    pfx = S(der(read(it["file"])))
    check(pfx[0].int() == 3, "PFX version 3")
    check(oname(pfx[1].kids()[0]) == "data", "authSafe content type")
    auth = pfx[1].kids()[1].kids()[0]
    check(auth.tag == 0x04, "authSafe OCTET STRING")
    mac_data = S(pfx[2])
    dinfo, salt, iters = S(mac_data[0]), mac_data[1].body, mac_data[2].int()
    check(len(mac_data) == 3 and mac_data[1].tag == 0x04 and dinfo[1].tag == 0x04 and alg_is(dinfo[0], "sha256") and iters == it["mac_iterations"] and salt.hex() == it["mac_salt"],
          "MAC parameters")
    key = pkcs12_mac_key(it["password"], salt, iters)
    check(hmac.compare_digest(hmac.new(key, auth.body, hashlib.sha256).digest(), dinfo[1].body), "MAC")
    bags = []
    for ci in der(auth.body).kids():
        check(oname(ci.kids()[0]) == "data", "unencrypted SafeContents")
        for bag in der(ci.kids()[1].kids()[0].body).kids():
            parts = bag.kids()
            attrs = {}
            if len(parts) > 2:
                for a in parts[2].kids():
                    t, vals = a.kids()
                    attrs[oname(t)] = vals.kids()[0]
            bags.append((oname(parts[0]), parts[1].kids()[0], attrs))
    found = []
    leaf = certs["leaf"]
    for kind, val, attrs in bags:
        if kind == "certBag":
            t, v = val.kids()
            check(oname(t) == "x509Certificate", "certBag type")
            c = Cert(v.kids()[0].body)
            who = next((k for k, x in certs.items() if x.raw == c.raw), None)
            check(who is not None, "PKCS#12 certBag matches no known corpus certificate")
            found.append(f"certBag:{who}")
        else:
            f = val.kids()
            check(f[0].int() == 0 and alg_is(f[1], "rsaEncryption") and f[2].tag == 0x04, "PrivateKeyInfo")
            k = [x.int() for x in der(f[2].body).kids()]
            ver, n, e, d, p, q, dp, dq, qi = k
            check(ver == 0 and n == p * q and n == leaf.n and e == leaf.e, "private key matches the leaf certificate")
            check(d * e % ((p - 1) * (q - 1) // _gcd(p - 1, q - 1)) == 1 and dp == d % (p - 1) and dq == d % (q - 1)
                  and qi * q % p == 1, "CRT parameters")
            found.append("keyBag:leaf")
        if attrs:
            check(attrs["friendlyName"].tag == 0x1E and attrs["friendlyName"].body.decode("utf-16-be") == it["friendly_name"],
                  "friendlyName (BMPString)")
            check(attrs["localKeyID"].body == hashlib.sha1(leaf.raw).digest() and attrs["localKeyID"].body.hex()
                  == it["local_key_id"], "localKeyID")
    check(found == it["bags"], f"bags {found}")


def _gcd(a: int, b: int) -> int:
    while b:
        a, b = b, a % b
    return a


# ================================================================ Ed25519 verification (RFC 8032 5.1.7), minisign, signify

Q = 2 ** 255 - 19
L = 2 ** 252 + 27742317777372353535851937790883648493
D = (-121665 * pow(121666, Q - 2, Q)) % Q
SQRT_M1 = pow(2, (Q - 1) // 4, Q)


def point_decode(s: bytes) -> Optional[Tuple[int, int, int, int]]:
    y = int.from_bytes(s, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    if y >= Q:
        return None
    u, v = (y * y - 1) % Q, (D * y * y + 1) % Q
    x = u * pow(v, 3, Q) * pow(u * pow(v, 7, Q), (Q - 5) // 8, Q) % Q
    if (v * x * x - u) % Q:
        if (v * x * x + u) % Q:
            return None
        x = x * SQRT_M1 % Q
    if x == 0 and sign:
        return None
    if x % 2 != sign:
        x = Q - x
    return (x, y, 1, x * y % Q)


def padd(a: Tuple, b: Tuple) -> Tuple:
    x1, y1, z1, t1 = a
    x2, y2, z2, t2 = b
    A, B = (y1 - x1) * (y2 - x2) % Q, (y1 + x1) * (y2 + x2) % Q
    C, Dd = t1 * 2 * D * t2 % Q, z1 * 2 * z2 % Q
    E, F, G, H = B - A, Dd - C, Dd + C, B + A
    return (E * F % Q, G * H % Q, F * G % Q, E * H % Q)


def pmul(k: int, p: Tuple) -> Tuple:
    r = (0, 1, 1, 0)
    for bit in bin(k)[2:]:
        r = padd(r, r)
        if bit == "1":
            r = padd(r, p)
    return r


def pequal(a: Tuple, b: Tuple) -> bool:
    return (a[0] * b[2] - b[0] * a[2]) % Q == 0 and (a[1] * b[2] - b[1] * a[2]) % Q == 0


BASE = point_decode((4 * pow(5, Q - 2, Q) % Q).to_bytes(32, "little"))


def ed25519_verify(pub: bytes, msg: bytes, sig: bytes) -> bool:
    if len(pub) != 32 or len(sig) != 64:
        return False
    A, R = point_decode(pub), point_decode(sig[:32])
    s = int.from_bytes(sig[32:], "little")
    if A is None or R is None or s >= L:
        return False
    k = int.from_bytes(hashlib.sha512(sig[:32] + pub + msg).digest(), "little") % L
    return pequal(pmul(8 * s, BASE), padd(pmul(8, R), pmul(8 * k, A)))


def verify_minisign(it: Dict) -> None:
    pub_lines = read(it["pubkey_file"]).split(b"\n")
    check(pub_lines[0].decode() == it["untrusted_comments"][1] and it["key_id"].upper() in it["untrusted_comments"][1],
          "public key comment names the key id")
    check(pub_lines[0].startswith(b"untrusted comment: ") and pub_lines[2:] == [b""], "public key file lines")
    pk = base64.b64decode(pub_lines[1], validate=True)
    check(len(pk) == 42 and pk[:2] == b"Ed", "public key: Ed, key id, key")
    check(pk[2:10][::-1].hex() == it["key_id"] and pk[10:].hex() == it["public_key"], "key id and key")
    lines = read(it["file"]).split(b"\n")
    check(len(lines) == 5 and lines[4] == b"" and lines[0].startswith(b"untrusted comment: ")
          and lines[2].startswith(b"trusted comment: "), "signature file lines")
    check(lines[0].decode() == it["untrusted_comments"][0], "untrusted comment")
    sig = base64.b64decode(lines[1], validate=True)
    check(len(sig) == 74 and sig[:2].decode() == it["algorithm"] and sig[2:10] == pk[2:10], "signature header")
    content = read(it["signed_file"])
    msg = hashlib.blake2b(content, digest_size=64).digest() if sig[:2] == b"ED" else content
    check(ed25519_verify(pk[10:], msg, sig[10:]), "Ed25519 signature")
    tc = lines[2][len(b"trusted comment: "):]
    check(tc.decode() == it["trusted_comment"], "trusted comment")
    check(ed25519_verify(pk[10:], sig[10:] + tc, base64.b64decode(lines[3], validate=True)), "global signature")
    check(not ed25519_verify(pk[10:], msg + b"x", sig[10:]), "a changed message must fail")


def verify_signify(it: Dict) -> None:
    pl = read(it["pubkey_file"]).split(b"\n")
    sl = read(it["file"]).split(b"\n")
    for lines in (pl, sl):
        check(len(lines) == 3 and lines[2] == b"" and lines[0].startswith(b"untrusted comment: "), "signify lines")
    check([sl[0].decode(), pl[0].decode()] == it["untrusted_comments"]
          and os.path.basename(it["pubkey_file"]) in it["untrusted_comments"][0], "untrusted comments")
    pk, sig = base64.b64decode(pl[1], validate=True), base64.b64decode(sl[1], validate=True)
    check(pk[:2] == sig[:2] == b"Ed" and pk[2:10] == sig[2:10] and pk[2:10].hex() == it["key_num"], "key number")
    check(len(pk) == 42 and len(sig) == 74 and pk[10:].hex() == it["public_key"], "sizes")
    check(ed25519_verify(pk[10:], read(it["signed_file"]), sig[10:]), "Ed25519 signature")


# ================================================================ ELF

class Elf:
    def __init__(self, d: bytes) -> None:
        self.d = d
        check(d[:4] == b"\x7fELF" and d[4] == 2 and d[5] == 1 and d[6] == 1, "ELF64 little-endian version 1")
        (self.type, self.machine, ver, self.entry, phoff, shoff, flags, ehsize, phentsize, phnum, shentsize, shnum,
         shstrndx) = struct.unpack_from("<HHIQQQIHHHHHH", d, 16)
        check(ver == 1 and ehsize == 64 and shentsize == 64 and (phnum == 0 or phentsize == 56), "ELF header sizes")
        self.ph = [struct.unpack_from("<IIQQQQQQ", d, phoff + 56 * k) for k in range(phnum)]
        raw = [struct.unpack_from("<IIQQQQIIQQ", d, shoff + 64 * k) for k in range(shnum)]
        check(raw[0] == (0,) * 10, "null section header")
        names = raw[shstrndx]
        self.sh = []
        for r in raw:
            nm = d[names[4] + r[0]:d.index(b"\0", names[4] + r[0])].decode()
            self.sh.append({"name": nm, "type": r[1], "flags": r[2], "addr": r[3], "off": r[4], "size": r[5],
                            "link": r[6], "info": r[7], "align": r[8], "entsize": r[9]})
            if r[1] != 8:
                check(r[4] + r[5] <= len(d), f"section {nm} inside the file")
            if r[8] > 1:
                check(r[4] % r[8] == 0 and r[3] % r[8] == 0, f"section {nm} alignment")
        for p in self.ph:
            check(p[2] + p[5] <= len(d) and p[6] >= p[5], "segment inside the file")
            if p[0] == 1:
                check(p[2] % p[7] == p[3] % p[7], "PT_LOAD offset and address congruent modulo alignment")

    def sec(self, name: str) -> Dict:
        return next(s for s in self.sh if s["name"] == name)

    def data(self, s: Dict) -> bytes:
        return self.d[s["off"]:s["off"] + s["size"]]

    def symbols(self, s: Dict) -> List[Dict]:
        strs = self.data(self.sh[s["link"]])
        check(s["entsize"] == 24 and s["size"] % 24 == 0, "symbol entry size")
        out = []
        for k in range(s["size"] // 24):
            nm, info, other, shndx, value, size = struct.unpack_from("<IBBHQQ", self.d, s["off"] + 24 * k)
            out.append({"name": strs[nm:strs.index(b"\0", nm)].decode(), "bind": info >> 4, "type": info & 15,
                        "shndx": shndx, "value": value, "size": size})
        first_global = next((k for k, x in enumerate(out) if x["bind"] != 0), len(out))
        check(s["info"] == first_global and all(x["bind"] != 0 for x in out[first_global:]),
              "sh_info is the first non-local symbol")
        return out

    def vaddr_bytes(self, addr: int, n: int) -> bytes:
        for p in self.ph:
            if p[0] == 1 and p[3] <= addr and addr + n <= p[3] + p[5]:
                return self.d[p[2] + addr - p[3]:p[2] + addr - p[3] + n]
        raise Bad(f"address {addr:#x} not in a PT_LOAD")


PT = {1: "LOAD", 2: "DYNAMIC", 4: "NOTE", 0x6474E551: "GNU_STACK"}


def elf_hash(name: bytes) -> int:
    h = 0
    for c in name:
        h = (h << 4) + c
        g = h & 0xF0000000
        h = (h ^ (g >> 24)) & ~g & 0xFFFFFFFF
    return h


def verify_elf(it: Dict) -> None:
    e = Elf(read(it["file"]))
    check({62: "x86-64", 183: "aarch64"}[e.machine] == it["machine"], "machine")
    check({1: "REL", 2: "EXEC", 3: "DYN"}[e.type] == it["elf_type"], "type")
    check([s["name"] for s in e.sh[1:]] == it["sections"], "sections")
    if "segments" in it:
        check([PT[p[0]] for p in e.ph] == it["segments"], "segments")
    check([list(p) for p in e.ph] == it["program_headers"], "program headers")
    check([{k: s[k] for k in ("name", "type", "flags", "addr", "off", "size", "link", "info", "align", "entsize")} for s in e.sh[1:]]
          == it["section_headers"], "section headers")
    for sname, want in it["symtabs"].items():
        got = [{"name": s["name"], "info": (s["bind"] << 4) | s["type"], "shndx": s["shndx"], "value": s["value"],
                "size": s["size"]} for s in e.symbols(e.sec(sname))]
        check(got == want, f"{sname}")
    if "comment" in it:
        check(e.data(e.sec(".comment")) == it["comment"].encode() + b"\0", ".comment")
    if it.get("executable") and os.name == "posix":
        check(os.stat(os.path.join(HERE, "formats", it["file"])).st_mode & 0o111, "executable bit")
    if it["elf_type"] == "EXEC":
        check(e.entry == it["entry"], "entry")
        text = e.sec(".text")
        check(text["addr"] == e.entry and text["flags"] & 4, "entry is the start of .text")
        if it["machine"] == "aarch64":
            check(e.data(text).hex() == it["code"] == e.vaddr_bytes(e.entry, 12).hex(), "code")
            check(e.ph[0][7] == 0x10000, "64 KiB segment alignment")
        else:
            code = e.data(text)
            # mov eax, 1; mov edi, 1; lea rsi, [rip+X]; mov edx, len; syscall; mov eax, 60; mov edi, code; syscall
            check(code[0:10] == bytes.fromhex("b801000000bf01000000") and code[10:13] == b"\x48\x8d\x35", "write call")
            msg_addr = e.entry + 17 + struct.unpack_from("<i", code, 13)[0]
            n = struct.unpack_from("<I", code, 18)[0]
            check(code[17] == 0xBA and code[22:24] == b"\x0f\x05", "write length and syscall")
            check(e.vaddr_bytes(msg_addr, n).decode() == it["stdout"], "message written")
            check(code[24:29] == bytes.fromhex("b83c000000") and code[29] == 0xBF and code[34:36] == b"\x0f\x05",
                  "exit call")
            check(struct.unpack_from("<I", code, 30)[0] == it["exit_code"], "exit code")
            syms = {s["name"]: s for s in e.symbols(e.sec(".symtab"))}
            check(syms["_start"]["value"] == e.entry and syms["message"]["value"] == msg_addr, "symbols")
            check(e.ph[1][1] == 6, "non-executable stack")
    if it["elf_type"] == "DYN":
        dyn_ph = next(p for p in e.ph if p[0] == 2)
        ents = {}
        for k in range(dyn_ph[5] // 16):
            t, v = struct.unpack_from("<qQ", e.d, dyn_ph[2] + 16 * k)
            if t == 0:
                break
            ents[t] = v
        strtab = e.vaddr_bytes(ents[5], ents[10])
        check(strtab[ents[14]:strtab.index(b"\0", ents[14])].decode() == it["soname"], "DT_SONAME")
        check(ents[11] == 24, "DT_SYMENT")
        nb, nc = struct.unpack("<II", e.vaddr_bytes(ents[4], 8))
        table = struct.unpack(f"<{nb + nc}I", e.vaddr_bytes(ents[4] + 8, 4 * (nb + nc)))
        buckets, chains = table[:nb], table[nb:]
        check(nb == it["hash_buckets"], "hash buckets")

        def lookup(name: str) -> Optional[Tuple]:
            k = buckets[elf_hash(name.encode()) % nb]
            while k:
                nm, info, other, shndx, value, size = struct.unpack("<IBBHQQ", e.vaddr_bytes(ents[6] + 24 * k, 24))
                if strtab[nm:strtab.index(b"\0", nm)] == name.encode():
                    return info, shndx, value, size
                k = chains[k]
            return None

        for x in it["exports"]:
            r = lookup(x["name"])
            check(r is not None and r[0] == 0x12 and r[2] == x["value"], f"{x['name']}: found through DT_HASH")
            check(e.sh[r[1]]["name"] == ".text", f"{x['name']}: in .text")
        check(lookup("missing") is None, "a name not exported is not found")
        for x, code, ret in ((it["exports"][0], b"\xb8\x2a\x00\x00\x00\xc3", 42),):
            check(e.vaddr_bytes(x["value"], len(code)) == code, "answer() returns 42")
        check(e.vaddr_bytes(it["exports"][1]["value"], 4) == bytes.fromhex("8d0437c3"), "add() is lea eax, [rdi+rsi]")
        note = e.data(e.sec(".note.gnu.build-id"))
        namesz, descsz, typ = struct.unpack_from("<III", note)
        check((namesz, descsz, typ) == (4, 20, 3) and note[12:16] == b"GNU\0", "build-id note")
        check(note[16:36].hex() == it["build_id"], "build id")
        zeroed = bytearray(e.d)
        off = e.sec(".note.gnu.build-id")["off"]
        zeroed[off + 16:off + 36] = bytes(20)
        check(hashlib.sha1(bytes(zeroed)).hexdigest() == it["build_id"], "build id is SHA-1 of the file with it zeroed")
        check(any(p[0] == 1 and p[1] == 6 and p[2] == dyn_ph[2] for p in e.ph), "dynamic section in a RW segment")
        check(next(p for p in e.ph if p[0] == 0x6474E551)[1] == 6, "non-executable stack")


MODULE_MAGIC = b"~Module signature appended~\n"


def verify_kmod(it: Dict, certs: Dict[str, Cert]) -> None:
    d = read(it["file"])
    check(d.endswith(MODULE_MAGIC), "signature magic")
    algo, hash_, id_type, signer_len, key_id_len, sig_len = struct.unpack(">BBBBB3xI", d[-len(MODULE_MAGIC) - 12:-len(MODULE_MAGIC)])
    check((algo, hash_, id_type, signer_len, key_id_len) == (0, 0, 2, 0, 0), "struct module_signature (PKEY_ID_PKCS7)")
    module = d[:len(d) - len(MODULE_MAGIC) - 12 - sig_len]
    check(len(module) == it["unsigned_bytes"] and sha(module) == it["unsigned_sha256"], "unsigned module")
    sd = SignedData(d[len(module):len(module) + sig_len])
    check(sd.content_type == "data" and sd.econtent is None and not sd.certs and sd.digest_algs == ["sha256"],
          "detached, no certificates")
    attrs = sd.signer(certs[it["signature"]["signer"]], module)
    check(not attrs, "no signed attributes")
    check(sig_len == it["signature"]["bytes"], "signature size")
    e = Elf(module)
    check(e.type == 1 and e.machine == 62 and not e.ph, "relocatable, no program headers")
    check([s["name"] for s in e.sh[1:]] == it["sections"], "sections")
    mi = e.data(e.sec(".modinfo")).split(b"\0")
    check(mi[-1] == b"" and [x.decode().split("=", 1) for x in mi[:-1]] == it["modinfo"], "modinfo")
    syms = e.symbols(e.sec(".symtab"))
    check([s["name"] for s in syms if s["bind"] == 1] == it["symbols"], "global symbols")
    check([list(p) for p in e.ph] == it["program_headers"] == [], "no program headers")
    check([{k: s[k] for k in ("name", "type", "flags", "addr", "off", "size", "link", "info", "align", "entsize")} for s in e.sh[1:]]
          == it["section_headers"], "section headers")
    check([{"name": s["name"], "info": (s["bind"] << 4) | s["type"], "shndx": s["shndx"], "value": s["value"],
            "size": s["size"]} for s in syms] == it["symtabs"][".symtab"], "symbol table")
    rela = e.sec(".rela.gnu.linkonce.this_module")
    check(rela["type"] == 4 and e.sh[rela["info"]]["name"] == ".gnu.linkonce.this_module"
          and e.sh[rela["link"]]["name"] == ".symtab", "relocation section links")
    relocs = []
    for k in range(rela["size"] // 24):
        off, info, add = struct.unpack_from("<QQq", e.d, rela["off"] + 24 * k)
        check(info & 0xFFFFFFFF == 1 and add == 0, "R_X86_64_64")
        relocs.append({"offset": off, "symbol": syms[info >> 32]["name"], "type": "R_X86_64_64"})
    check(relocs == it["relocations"], "relocations")
    tm = e.data(e.sec(".gnu.linkonce.this_module"))
    check(tm[0x18:0x18 + 12] == b"corpus_test\0", "this_module name")


# ================================================================ PE/COFF and Authenticode

class Pe:
    def __init__(self, d: bytes) -> None:
        self.d = d
        check(d[:2] == b"MZ", "MZ")
        self.lfanew = struct.unpack_from("<I", d, 0x3C)[0]
        check(d[self.lfanew:self.lfanew + 4] == b"PE\0\0", "PE signature")
        c = self.lfanew + 4
        self.machine, nsec, self.timestamp, symp, nsym, optsz, self.chars = struct.unpack_from("<HHIIIHH", d, c)
        check(symp == 0 and nsym == 0, "no COFF symbol table in an image")
        o = c + 20
        self.opt = o
        magic = struct.unpack_from("<H", d, o)[0]
        self.plus = magic == 0x20B
        check(magic in (0x10B, 0x20B) and optsz == (240 if self.plus else 224), "optional header")
        self.entry = struct.unpack_from("<I", d, o + 16)[0]
        if self.plus:
            self.image_base = struct.unpack_from("<Q", d, o + 24)[0]
        else:
            self.image_base = struct.unpack_from("<I", d, o + 28)[0]
        (self.sect_align, self.file_align) = struct.unpack_from("<II", d, o + 32)
        self.size_image, self.size_headers, self.checksum, self.subsystem, self.dllchars = \
            struct.unpack_from("<IIIHH", d, o + 56)
        dd = o + (112 if self.plus else 96)
        check(struct.unpack_from("<I", d, dd - 4)[0] == 16, "16 data directories")
        self.dirs = [struct.unpack_from("<II", d, dd + 8 * k) for k in range(16)]
        self.cs_off, self.sec_dir_off = o + 64, dd + 32
        st = o + optsz
        self.sections = []
        for k in range(nsec):
            nm, vsize, rva, rsize, rptr, _, _, _, _, ch = struct.unpack_from("<8sIIIIIIHHI", d, st + 40 * k)
            check(rva % self.sect_align == 0 and rptr % self.file_align == 0 and rsize % self.file_align == 0,
                  "section alignment")
            self.sections.append({"name": nm.rstrip(b"\0").decode(), "rva": rva, "vsize": vsize, "rsize": rsize,
                                  "ptr": rptr, "chars": ch})
        check(self.size_headers >= st + 40 * nsec and self.size_headers % self.file_align == 0, "SizeOfHeaders")
        last = self.sections[-1]
        check(self.size_image == -(-(last["rva"] + last["vsize"]) // self.sect_align) * self.sect_align, "SizeOfImage")

    def rva(self, rva: int, n: int) -> bytes:
        for s in self.sections:
            if s["rva"] <= rva and rva + n <= s["rva"] + max(s["vsize"], s["rsize"]):
                return self.d[s["ptr"] + rva - s["rva"]:s["ptr"] + rva - s["rva"] + n]
        raise Bad(f"RVA {rva:#x} not in a section")

    def cstr(self, rva: int) -> str:
        out = bytearray()
        while True:
            c = self.rva(rva + len(out), 1)
            if c == b"\0":
                return out.decode()
            out += c

    def compute_checksum(self) -> int:
        b = bytearray(self.d)
        b[self.cs_off:self.cs_off + 4] = bytes(4)
        if len(b) % 2:
            b.append(0)
        s = 0
        for k in range(0, len(b), 2):
            s += b[k] | (b[k + 1] << 8)
            s = (s & 0xFFFF) + (s >> 16)
        return ((s + (s >> 16)) & 0xFFFF) + len(self.d)


def verify_pe(it: Dict, certs: Dict[str, Cert]) -> None:
    p = Pe(read(it["file"]))
    check(p.plus == it["pe32_plus"] and p.machine == it["machine"] and p.chars == it["characteristics"], "COFF header")
    check((p.subsystem, p.dllchars, p.image_base, p.entry) ==
          (it["subsystem"], it["dll_characteristics"], it["image_base"], it["entry_rva"]), "optional header")
    check(p.timestamp == it["timestamp"] and p.size_image == it["size_of_image"] and p.size_headers == it["size_of_headers"],
          "sizes and timestamp")
    check(p.d[0x40:0x40 + 14] == bytes.fromhex("0e1fba0e00b409cd21b8014ccd21") and b"cannot be run in DOS mode" in p.d[:0x80],
          "MS-DOS stub")
    check(p.checksum == p.compute_checksum() == it["checksum"], "checksum")
    got = [{"name": s["name"], "rva": s["rva"], "virtual_size": s["vsize"], "characteristics": s["chars"],
            "sha256": sha(p.d[s["ptr"]:s["ptr"] + s["vsize"]])} for s in p.sections]
    check(got == it["sections"], "sections")
    check(any(s["rva"] <= p.entry < s["rva"] + s["vsize"] and s["chars"] & 0x20000000 for s in p.sections),
          "entry point in an executable section")
    if "imports" in it:
        rva, size = p.dirs[1]
        imports: Dict[str, List[str]] = {}
        k = 0
        while True:
            ilt, _, _, name_rva, iat = struct.unpack("<IIIII", p.rva(rva + 20 * k, 20))
            if not (ilt or name_rva or iat):
                break
            dll, funcs, j = p.cstr(name_rva), [], 0
            while True:
                w = 8 if p.plus else 4
                ent = int.from_bytes(p.rva(ilt + w * j, w), "little")
                check(ent == int.from_bytes(p.rva(iat + w * j, w), "little"), "IAT equals ILT on disk")
                if not ent:
                    break
                check(not ent >> (63 if p.plus else 31), "import by name")
                funcs.append(p.cstr(ent + 2))
                j += 1
            imports[dll] = funcs
            check(p.dirs[12] == (iat, (len(funcs) + 1) * 8), "IAT directory")
            k += 1
        check(size == 20 * (k + 1) and imports == it["imports"], "imports")
        # the code calls through the IAT slots by RIP-relative addressing
        text = p.sections[0]
        code = p.d[text["ptr"]:text["ptr"] + text["vsize"]]
        targets = []
        for k in range(len(code) - 6):
            if code[k:k + 2] == b"\xff\x15":
                targets.append(text["rva"] + k + 6 + struct.unpack_from("<i", code, k + 2)[0])
        iat = p.dirs[12][0]
        names = it["imports"]["KERNEL32.dll"]
        check([names[(t - iat) // 8] for t in targets] == ["GetStdHandle", "WriteFile", "ExitProcess"], "calls")
        lea = code.index(b"\x48\x8d\x15")
        msg_rva = text["rva"] + lea + 7 + struct.unpack_from("<i", code, lea + 3)[0]
        check(p.rva(msg_rva, len(it["message"])).decode() == it["message"], "message")
    if "exports" in it:
        rva, size = p.dirs[0]
        (_, ts, _, _, name_rva, base, nfunc, nnames, aof, aon, aoo) = struct.unpack("<IIHHIIIIIII", p.rva(rva, 40))
        check(p.cstr(name_rva) == it["dll_name"] and base == it["ordinal_base"] and ts == it["timestamp"], "export header")
        funcs = struct.unpack(f"<{nfunc}I", p.rva(aof, 4 * nfunc))
        names = [p.cstr(r) for r in struct.unpack(f"<{nnames}I", p.rva(aon, 4 * nnames))]
        ords = struct.unpack(f"<{nnames}H", p.rva(aoo, 2 * nnames))
        check(names == sorted(names, key=str.encode), "export names sorted for binary search")
        by_idx = dict(zip(ords, names))
        ex = []
        for k, f in enumerate(funcs):
            e: Dict = {"ordinal": base + k, "name": by_idx.get(k)}
            if rva <= f < rva + size:
                e["forwarder"] = p.cstr(f)
            else:
                e["rva"] = f
            ex.append(e)
        check(ex == it["exports"], "exports")
    if "relocations" in it:
        rva, size = p.dirs[5]
        found, k = [], 0
        while k < size:
            page, bsize = struct.unpack("<II", p.rva(rva + k, 8))
            check(bsize >= 8 and bsize % 4 == 0, "relocation block size")
            for j in range((bsize - 8) // 2):
                (w,) = struct.unpack("<H", p.rva(rva + k + 8 + 2 * j, 2))
                t, off = w >> 12, w & 0xFFF
                if t == 0:
                    continue
                at = page + off
                width = {3: 4, 10: 8}[t]
                found.append({"rva": at, "type": {3: "HIGHLOW", 10: "DIR64"}[t],
                              "points_to": int.from_bytes(p.rva(at, width), "little")})
            k += bsize
        check(found == it["relocations"], "base relocations")
        for r in found:
            target = p.rva(r["points_to"] - p.image_base, 4)
            check(target, "relocated pointer lands inside the image")
        if "version_string" in it:
            check(p.cstr(found[0]["points_to"] - p.image_base) == it["version_string"], "version() string")
        if "label" in it:
            check(p.cstr(found[0]["points_to"] - p.image_base) == it["label"], "EFI label string")
    sec_off, sec_size = p.dirs[4]
    if "authenticode" not in it:
        check(sec_off == sec_size == 0, "no certificate table")
        return
    a = it["authenticode"]
    check((sec_off, sec_size) == (a["cert_table_offset"], a["cert_table_size"]) and sec_off + sec_size == len(p.d)
          and sec_off % 8 == 0, "certificate table at the end, 8-byte aligned")
    wlen, rev, typ = struct.unpack_from("<IHH", p.d, sec_off)
    check(wlen == sec_size and rev == 0x0200 and typ == 2, "WIN_CERTIFICATE")
    blob = p.d[sec_off + 8:sec_off + wlen]
    n = Node(blob, 0)
    check(not any(blob[n.end:]), "WIN_CERTIFICATE padding is zeros")
    digest = hashlib.sha256(p.d[:p.cs_off] + p.d[p.cs_off + 4:p.sec_dir_off] + p.d[p.sec_dir_off + 8:sec_off]).digest()
    check(digest.hex() == a["pe_digest"], "Authenticode digest")
    sd = SignedData(blob[:n.end])
    check(sd.content_type == "spcIndirectData" and sd.version == 1, "SignedData content type")
    check_set_order(sd.certs_node, "certificates")
    check(sorted(c.raw for c in sd.certs) == sorted(certs[c].raw for c in a["certificates"]), "embedded certificates")
    spc = sd.econtent
    data, dig = spc.kids()
    t, val = data.kids()
    check(oname(t) == "spcPeImageData", "SPC_PE_IMAGE_DATA")
    flags, link = val.kids()
    check(flags.raw == b"\x03\x01\x00" and link.tag == 0xA0 and link.kids()[0].tag == 0xA2, "SpcPeImageData")
    check(link.kids()[0].kids()[0].tag == 0x80 and link.kids()[0].kids()[0].body.decode("utf-16-be") == "<<<Obsolete>>>",
          "SpcLink file")
    alg, value = dig.kids()
    check(alg_is(alg, "sha256") and value.tag == 0x04 and value.body == digest, "SpcIndirectDataContent digest")
    leaf = certs[a["signer"]]
    attrs = sd.signer(leaf, None)
    check(sorted(attrs) == sorted(a["signed_attributes"]), "signed attributes")
    check(oname(attrs["contentType"]) == "spcIndirectData", "contentType attribute")
    check(attrs["messageDigest"].body == hashlib.sha256(spc.body).digest(),
          "messageDigest covers the SpcIndirectDataContent value without its tag and length")
    check([oname(x) for x in attrs["spcStatementType"].kids()] == ["individualCodeSigning"], "statement type")
    check(leaf.signed_by(certs["root"]), "signer chains to the root")


# ================================================================ main

def verify_item(it: Dict, certs: Dict[str, Cert]) -> None:
    data = read(it["file"])
    check(len(data) == it["bytes"] and sha(data) == it["sha256"], "file hash")
    for rel, h in it["other_files"].items():
        b = read(rel)
        check(len(b) == h["bytes"] and sha(b) == h["sha256"], f"{rel}: hash")
    k = it["kind"]
    if k == "elf":
        verify_elf(it)
    elif k == "kmod":
        verify_kmod(it, certs)
    elif k == "pe":
        verify_pe(it, certs)
    elif k == "x509":
        verify_cert(it, Cert(data if it["file"].endswith(".der") else pem_blocks(data)[0][1]), certs)
    elif k == "pem-bundle":
        blocks = pem_blocks(data)
        check([b for _, b in blocks] == [certs[c].raw for c in it["certificates"]], "certificates in the bundle")
        check(blocks[0][0] == (b"\r\n", 76) and blocks[1][0] == (b"\n", 64), "line ends and widths")
        text = [l.decode() for l in data.splitlines() if not l.startswith(b"-----") and (l.startswith(b"#") or not l)]
        check(text == it["text_lines"], "comment lines")
    elif k == "pkcs7":
        sd = SignedData(data)
        check(sd.content_type == "data" and sd.econtent is None and not sd.signers and not sd.digest_algs, "certs only")
        check([c.raw for c in sd.certs] == [certs[c].raw for c in it["certificates"]], "certificates")
    elif k == "cms":
        sd = SignedData(data)
        content = read(it["content_file"])
        check(sha(content) == it["content_sha256"], "content")
        check(sd.content_type == "data" and sd.econtent is None and [c.raw for c in sd.certs] == [certs["leaf"].raw],
              "detached, signer certificate included")
        attrs = sd.signer(certs[it["signer"]], None)
        check(oname(attrs["contentType"]) == "data" and gentime(attrs["signingTime"]) == it["signing_time"],
              "contentType and signingTime")
        check(attrs["messageDigest"].body == hashlib.sha256(content).digest(), "messageDigest")
    elif k == "pkcs12":
        verify_p12(it, certs)
    elif k == "minisign":
        verify_minisign(it)
    elif k == "signify":
        verify_signify(it)
    else:
        raise Bad(f"unknown kind {k}")


def pem_blocks(data: bytes) -> List[Tuple[Tuple[bytes, int], bytes]]:
    out = []
    p = 0
    while True:
        s = data.find(b"-----BEGIN CERTIFICATE-----", p)
        if s < 0:
            return out
        e = data.index(b"-----END CERTIFICATE-----", s)
        body = data[s + 27:e]
        eol = b"\r\n" if body.startswith(b"\r\n") else b"\n"
        lines = body.split(eol)[1:-1]
        check(all(len(x) == len(lines[0]) for x in lines[:-1]) and 0 < len(lines[-1]) <= len(lines[0]), "line widths")
        out.append(((eol, len(lines[0])), base64.b64decode(b"".join(lines), validate=True)))
        p = e + 25


def main() -> None:
    manifest = json.load(open(os.path.join(HERE, "manifest.json"), encoding="utf-8"))
    by = {it["id"]: it for it in manifest["items"]}
    certs = {"root": Cert(read(by["c01-test-root-ca-der"]["file"])),
             "leaf": Cert(pem_blocks(read(by["c02-test-code-signing-pem"]["file"]))[0][1])}
    listed = set()
    for it in manifest["items"]:
        listed.add(it["file"])
        listed.update(it["other_files"])
        try:
            verify_item(it, certs)
            print(f"OK   {it['kind']:<11} {it['id']}")
        except Exception as e:  # noqa: BLE001
            FAILS.append(it["id"])
            print(f"BAD  {it['kind']:<11} {it['id']}: {type(e).__name__}: {e}")
    on_disk = set()
    for root, _, files in os.walk(os.path.join(HERE, "formats")):
        for f in files:
            on_disk.add(os.path.relpath(os.path.join(root, f), os.path.join(HERE, "formats")).replace(os.sep, "/"))
    if on_disk != listed:
        FAILS.append("files")
        print(f"BAD  files not in the manifest or missing: {sorted(on_disk ^ listed)}")
    if FAILS:
        print(f"{len(FAILS)} FAILED")
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
