#!/usr/bin/env python3
"""
crosscheck_tools.py: read the binary-edge files with reference tools, when they are installed, and
compare what they find with manifest.json. Optional: not run in CI. Prints one line per check:
OK, KNOWN (a documented difference), DIFF (the tool disagrees; the line says how), or SKIP (tool or
platform missing).

Tools used: the files themselves (x01 runs on x86-64 Linux; x02 is loaded with ctypes), readelf,
objdump, file, openssl (x509, verify, crl2pkcs7, cms -verify, pkcs12), and the Python cryptography
package (certificates, PKCS#7, PKCS#12, RSA and Ed25519 signatures). Not used because they were not
available where this was written: osslsigncode, sbverify, pesign, minisign, signify, modinfo,
llvm-readobj, Windows (signtool verify /pa, running p01, loading p02) and a UEFI VM for p03.

Usage:  python3 crosscheck_tools.py
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import warnings
from typing import List

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "formats")
with open(os.path.join(ROOT, "manifest.json"), encoding="utf-8") as _mf:
    M = json.load(_mf)
BY = {it["id"]: it for it in M["items"]}
results: List[str] = []


def read_bytes(rel: str) -> bytes:
    with open(path(rel), "rb") as f:
        return f.read()


def report(status: str, what: str, detail: str = "") -> None:
    line = f"{status:<5} {what}" + (f": {detail}" if detail else "")
    results.append(line)
    print(line)


def path(rel: str) -> str:
    return os.path.join(OUT, rel)


def run(cmd: List[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)


def have(tool: str) -> bool:
    if shutil.which(tool):
        return True
    report("SKIP", tool, "not installed")
    return False


def native_checks() -> None:
    it = BY["x01-static-exit42"]
    if platform.system() == "Linux" and platform.machine() in ("x86_64", "AMD64"):
        r = subprocess.run([path(it["file"])], capture_output=True)
        ok = r.returncode == it["exit_code"] and r.stdout.decode() == it["stdout"]
        report("OK" if ok else "DIFF", "x01 runs", f"exit {r.returncode}, stdout {r.stdout!r}")
        lib = BY["x02-libanswer-so"]
        so = ctypes.CDLL(path(lib["file"]))
        got = (so.answer(), so.add(2, 3))
        report("OK" if got == (42, 5) else "DIFF", "x02 dlopen: answer(), add(2, 3)", str(got))
    else:
        report("SKIP", "x01/x02 native", "needs x86-64 Linux")


def readelf_checks() -> None:
    if not have("readelf"):
        return
    for iid in ("x01-static-exit42", "x02-libanswer-so", "x03-aarch64-exit0", "x04-corpus-test-ko"):
        it = BY[iid]
        r = run(["readelf", "-W", "-a", path(it["file"])])
        warn = [l for l in (r.stdout + r.stderr).splitlines() if "warning" in l.lower() or "error" in l.lower()]
        report("OK" if r.returncode == 0 and not warn else "DIFF", f"readelf -a {iid}", "; ".join(warn)[:200])
    so = BY["x02-libanswer-so"]
    r = run(["readelf", "-W", "-d", "--dyn-syms", "-n", path(so["file"])])
    ok = f"[{so['soname']}]" in r.stdout and so["build_id"] in r.stdout and all(
        f" {x['name']}" in r.stdout for x in so["exports"])
    report("OK" if ok else "DIFF", "readelf x02: SONAME, dynamic symbols, build id")
    ko = BY["x04-corpus-test-ko"]
    r = run(["readelf", "-W", "-p", ".modinfo", "-r", path(ko["file"])])
    ok = all(f"{k}={v}" in r.stdout for k, v in ko["modinfo"]) and all(
        x["symbol"] in r.stdout for x in ko["relocations"])
    report("OK" if ok else "DIFF", "readelf x04: .modinfo and relocations")


def objdump_checks() -> None:
    if not have("objdump"):
        return
    exe = BY["p01-console-x64-exe"]
    r = run(["objdump", "-p", path(exe["file"])])
    ok = all(f in r.stdout for f in exe["imports"]["KERNEL32.dll"]) and f"{exe['checksum']:08x}" in r.stdout
    report("OK" if ok else "DIFF", "objdump -p p01: imports and checksum")
    dll = BY["p02-plugin-x86-dll"]
    r = run(["objdump", "-p", path(dll["file"])])
    ok = "KERNEL32.GetTickCount" in r.stdout and "HIGHLOW" in r.stdout and all(
        x["name"] in r.stdout for x in dll["exports"] if x["name"])
    report("OK" if ok else "DIFF", "objdump -p p02: exports, forwarder, HIGHLOW relocation")
    efi = BY["p03-bootx64-efi-signed"]
    r = run(["objdump", "-p", path(efi["file"])])
    a = efi["authenticode"]
    ok = "(EFI application)" in r.stdout and "DIR64" in r.stdout and f"{a['cert_table_offset']:016x} {a['cert_table_size']:08x} Security" in r.stdout
    report("OK" if ok else "DIFF", "objdump -p p03: EFI subsystem, DIR64, security directory")


def openssl_checks(tmp: str) -> None:
    if not have("openssl"):
        return
    root_pem = os.path.join(tmp, "root.pem")
    run(["openssl", "x509", "-inform", "DER", "-in", path(BY["c01-test-root-ca-der"]["file"]), "-out", root_pem])
    leaf = path(BY["c02-test-code-signing-pem"]["file"])
    r = run(["openssl", "verify", "-CAfile", root_pem, "-purpose", "any", leaf])
    report("OK" if r.returncode == 0 else "DIFF", "openssl verify c02 against c01", r.stdout.strip() + r.stderr.strip())
    r = run(["openssl", "x509", "-in", leaf, "-noout", "-serial", "-ext", "extendedKeyUsage"])
    ok = f"serial={BY['c02-test-code-signing-pem']['serial']:X}" in r.stdout and "Code Signing" in r.stdout
    report("OK" if ok else "DIFF", "openssl x509 c02: serial, extendedKeyUsage")
    r = subprocess.run(["openssl", "crl2pkcs7", "-nocrl", "-certfile", path(BY["c03-ca-bundle-pem"]["file"]),
                        "-outform", "DER"], capture_output=True)
    same = r.stdout == read_bytes(BY["c04-chain-p7b"]["file"])
    report("OK" if same else "DIFF", "c04 is byte for byte what openssl crl2pkcs7 writes from c03")
    c05 = BY["c05-release-txt-p7s"]
    r = run(["openssl", "cms", "-verify", "-binary", "-inform", "DER", "-in", path(c05["file"]), "-content",
             path(c05["content_file"]), "-CAfile", root_pem, "-purpose", "any", "-out", os.devnull])
    report("OK" if r.returncode == 0 else "DIFF", "openssl cms -verify c05", r.stderr.strip()[:200])
    ko = BY["x04-corpus-test-ko"]
    d = read_bytes(ko["file"])
    n = ko["unsigned_bytes"]
    sig_len = ko["signature"]["bytes"]
    mod, sig = os.path.join(tmp, "mod"), os.path.join(tmp, "mod.p7")
    with open(mod, "wb") as f:
        f.write(d[:n])
    with open(sig, "wb") as f:
        f.write(d[n:n + sig_len])
    r = run(["openssl", "cms", "-verify", "-binary", "-inform", "DER", "-in", sig, "-content", mod, "-certfile", leaf,
             "-CAfile", root_pem, "-purpose", "any", "-out", os.devnull])
    report("OK" if r.returncode == 0 else "DIFF", "openssl cms -verify x04 module signature", r.stderr.strip()[:200])
    efi = BY["p03-bootx64-efi-signed"]
    pe = read_bytes(efi["file"])
    a = efi["authenticode"]
    blob = pe[a["cert_table_offset"] + 8:a["cert_table_offset"] + a["cert_table_size"]]
    auth = os.path.join(tmp, "auth.p7")
    with open(auth, "wb") as f:
        f.write(blob[:int.from_bytes(blob[2:4], "big") + 4])
    r = run(["openssl", "smime", "-verify", "-inform", "DER", "-in", auth, "-noverify", "-out", os.devnull])
    report("KNOWN" if "digest failure" in r.stderr else "DIFF", "openssl smime -verify p03",
           "digest failure, as expected: Authenticode's messageDigest covers SpcIndirectDataContent without its "
           "tag and length, which a PKCS#7 verifier does not know" if "digest failure" in r.stderr else r.stderr[:200])
    p12 = BY["c06-code-signing-p12"]
    r = run(["openssl", "pkcs12", "-in", path(p12["file"]), "-info", "-noenc", "-passin", f"pass:{p12['password']}"])
    ok = r.returncode == 0 and "MAC: sha256, Iteration 2048" in r.stdout + r.stderr and "BEGIN PRIVATE KEY" in r.stdout
    report("OK" if ok else "DIFF", "openssl pkcs12 -info c06", (r.stderr.strip().splitlines() or [""])[0][:200])


def cryptography_checks() -> None:
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ed25519, padding
        from cryptography.hazmat.primitives.serialization import pkcs7, pkcs12
    except ImportError:
        report("SKIP", "cryptography", "not installed")
        return
    root = x509.load_der_x509_certificate(read_bytes(BY["c01-test-root-ca-der"]["file"]))
    leaf = x509.load_pem_x509_certificate(read_bytes(BY["c02-test-code-signing-pem"]["file"]))
    try:
        leaf.verify_directly_issued_by(root)
        root.verify_directly_issued_by(root)
        report("OK", "cryptography: c02 issued by c01, c01 self-signed")
    except Exception as e:  # noqa: BLE001
        report("DIFF", "cryptography: chain", str(e))
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        certs = pkcs7.load_der_pkcs7_certificates(read_bytes(BY["c04-chain-p7b"]["file"]))
    ber = any("BER" in str(x.message) for x in w)
    certs_match = sorted(c.serial_number for c in certs) == sorted([root.serial_number, leaf.serial_number])
    if certs_match and ber:
        report("KNOWN", "cryptography: c04",
               "parsed with a warning: openssl writes the certificates SET in file order (leaf, root), not DER "
               "sorted order, and cryptography falls back to BER")
    elif certs_match:
        report("OK", "cryptography: c04", "2 matching certificates (OpenSSL backend parses unsorted SET without BER warning)")
    else:
        report("DIFF", "cryptography: c04", f"unexpected certificates: {[c.serial_number for c in certs]!r}")
    key, cert, extra = pkcs12.load_key_and_certificates(read_bytes(BY["c06-code-signing-p12"]["file"]),
                                                        BY["c06-code-signing-p12"]["password"].encode())
    ok = cert == leaf and extra == [root] and key.public_key().public_numbers() == leaf.public_key().public_numbers()
    report("OK" if ok else "DIFF", "cryptography: c06 key, certificate and chain")
    # Authenticode: verify the RSA signature over the signed attributes with the embedded leaf
    efi = BY["p03-bootx64-efi-signed"]
    pe = read_bytes(efi["file"])
    a = efi["authenticode"]
    blob = pe[a["cert_table_offset"] + 8:a["cert_table_offset"] + a["cert_table_size"]]
    n = int.from_bytes(blob[2:4], "big") + 4
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        embedded = pkcs7.load_der_pkcs7_certificates(blob[:n])
    report("OK" if sorted(c.serial_number for c in embedded) == sorted([root.serial_number, leaf.serial_number])
           else "DIFF", "cryptography: p03 embedded certificates parse as strict DER")
    # signature check: find the [0] signed attributes and the signature by walking the DER by hand
    from verify_corpus import S, SignedData, der  # noqa: E402  (the DER walk only; the RSA check is cryptography's)
    sd = SignedData(blob[:n])
    f = S(sd.signers[0])
    covered = b"\x31" + f[3].raw[1:]
    try:
        leaf.public_key().verify(f[5].body, covered, padding.PKCS1v15(), hashes.SHA256())
        report("OK", "cryptography: p03 Authenticode signature over its signed attributes")
    except Exception as e:  # noqa: BLE001
        report("DIFF", "cryptography: p03 Authenticode signature", str(e))
    payload = read_bytes("sig/s01-release.txt")
    for iid in ("s01-minisign", "s02-minisign-legacy"):
        it = BY[iid]
        pub = base64.b64decode(read_bytes(it["pubkey_file"]).split(b"\n")[1])
        lines = read_bytes(it["file"]).split(b"\n")
        sig = base64.b64decode(lines[1])
        msg = hashlib.blake2b(payload, digest_size=64).digest() if sig[:2] == b"ED" else payload
        pk = ed25519.Ed25519PublicKey.from_public_bytes(pub[10:])
        try:
            pk.verify(sig[10:], msg)
            pk.verify(base64.b64decode(lines[3]), sig[10:] + lines[2][len(b"trusted comment: "):])
            report("OK", f"cryptography Ed25519: {iid} signature and global signature")
        except Exception as e:  # noqa: BLE001
            report("DIFF", f"cryptography Ed25519: {iid}", str(e))
    it = BY["s03-signify"]
    pub = base64.b64decode(read_bytes(it["pubkey_file"]).split(b"\n")[1])
    sig = base64.b64decode(read_bytes(it["file"]).split(b"\n")[1])
    try:
        ed25519.Ed25519PublicKey.from_public_bytes(pub[10:]).verify(sig[10:], payload)
        report("OK", "cryptography Ed25519: s03 signify")
    except Exception as e:  # noqa: BLE001
        report("DIFF", "cryptography Ed25519: s03", str(e))


def file_checks() -> None:
    if not have("file"):
        return
    want = {"x01-static-exit42": "ELF 64-bit LSB executable, x86-64", "x02-libanswer-so": "ELF 64-bit LSB shared object",
            "x03-aarch64-exit0": "ARM aarch64", "x04-corpus-test-ko": "ELF 64-bit LSB relocatable",
            "p01-console-x64-exe": "PE32+ executable (console) x86-64", "p02-plugin-x86-dll": "PE32 executable (DLL)",
            "p03-bootx64-efi-signed": "PE32+ executable (EFI application) x86-64"}
    for iid, s in want.items():
        r = run(["file", "-b", path(BY[iid]["file"])])
        report("OK" if s in r.stdout else "DIFF", f"file {iid}", r.stdout.strip()[:100])


def main() -> int:
    sys.path.insert(0, ROOT)
    native_checks()
    readelf_checks()
    objdump_checks()
    with tempfile.TemporaryDirectory() as tmp:
        openssl_checks(tmp)
    cryptography_checks()
    file_checks()
    count = {k: sum(1 for r in results if r.startswith(k)) for k in ("OK", "KNOWN", "DIFF", "SKIP")}
    print(f"{len(results)} checks: " + ", ".join(f"{v} {k}" for k, v in count.items()))
    return 1 if count["DIFF"] else 0


if __name__ == "__main__":
    sys.exit(main())
