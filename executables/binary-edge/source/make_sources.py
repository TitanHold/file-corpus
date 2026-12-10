#!/usr/bin/env python3
"""
make_sources.py: write the hand-specified executables, certificates and signatures of the
binary-edge corpus to source/spec.json.

spec.json is what every file is written from, and the ground truth: what each ELF or PE file
exports, imports and returns, which certificate signs what, and which bytes each signature covers.
Readers are checked against these intentions.

Usage:  python3 source/make_sources.py   (rewrites source/spec.json)

TEST KEYS ONLY. The RSA and Ed25519 keys below are derived from fixed, published seeds, so anyone
can recompute them: they protect nothing and must never be trusted. Every certificate says
"TEST" and "NOT TRUSTED" in its subject. No real key, certificate or secret is in this corpus.
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Dict, Iterator

HERE = os.path.dirname(os.path.abspath(__file__))
T0 = 1767323046  # 2026-01-02T03:04:06Z

SMALL_PRIMES = [p for p in range(3, 2000) if all(p % k for k in range(2, int(p ** 0.5) + 1))]


def stream(seed: str) -> Iterator[int]:
    """1024-bit candidates from SHAKE-256(seed || counter)."""
    k = 0
    while True:
        yield int.from_bytes(hashlib.shake_256(f"{seed}/{k}".encode()).digest(128), "big")
        k += 1


def probable_prime(n: int) -> bool:
    if any(n % p == 0 for p in SMALL_PRIMES):
        return False
    d, s = n - 1, 0
    while d % 2 == 0:
        d, s = d // 2, s + 1
    for a in SMALL_PRIMES[:24]:
        x = pow(a, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(s - 1):
            x = x * x % n
            if x == n - 1:
                break
        else:
            return False
    return True


def test_rsa_key(seed: str, e: int = 65537) -> Dict:
    """A deterministic 2048-bit RSA test key: two 1024-bit primes with the top two bits set."""
    primes = []
    for c in stream(seed):
        c |= (3 << 1022) | 1
        if probable_prime(c) and (c - 1) % e and c not in primes:
            primes.append(c)
            if len(primes) == 2:
                break
    p, q = sorted(primes, reverse=True)
    return {"seed": seed, "p": format(p, "x"), "q": format(q, "x"), "e": e}


def ed25519_seed(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()


KEYS = {
    "root": test_rsa_key("file-corpus binary-edge TEST ONLY root CA key"),
    "leaf": test_rsa_key("file-corpus binary-edge TEST ONLY code signing key"),
    "minisign": {"seed": ed25519_seed("file-corpus binary-edge TEST ONLY minisign key"),
                 "key_id": "7e5e1c0dc0ffee01"},
    "signify": {"seed": ed25519_seed("file-corpus binary-edge TEST ONLY signify key"),
                "key_num": "5a17ab1e0b5e55ed"},
}

ROOT_NAME = [("C", "CA"), ("O", "file-corpus test keys"), ("CN", "File Corpus TEST Root CA (NOT TRUSTED)")]
LEAF_NAME = [("C", "CA"), ("O", "file-corpus test keys"), ("OU", "Prüfung und Signatur"),
             ("CN", "File Corpus TEST Code Signing (NOT TRUSTED)")]

CERTS = {
    "root": {"serial": 0x1001, "subject": ROOT_NAME, "issuer": "root", "key": "root",
             "not_before": 1767225600, "not_after": 2082758400,  # 2026-01-01 .. 2036-01-01
             "ca": True, "key_usage": ["keyCertSign", "cRLSign"], "eku": []},
    "leaf": {"serial": 0x7E57C0DE5161, "subject": LEAF_NAME, "issuer": "root", "key": "leaf",
             "not_before": 1767225600, "not_after": 1893456000,  # 2026-01-01 .. 2030-01-01
             "ca": False, "key_usage": ["digitalSignature"], "eku": ["codeSigning"]},
}

PAYLOAD = ("TitaniumOS release 2026.1 (corpus sample)\n"
           "This file is what the signatures in this directory sign.\n")

SPEC = {
    "keys": KEYS,
    "certs": CERTS,
    "payload": PAYLOAD,
    "items": [
        {"id": "x01-static-exit42", "kind": "elf", "file": "elf/x01-static-exit42", "build": "elf_static",
         "message": "hello from the binary-edge corpus\n", "exit_code": 42,
         "covers": ["ELF64 x86-64 ET_EXEC, statically linked, no interpreter: one PT_LOAD, PT_GNU_STACK",
                    "it runs: writes a line with the write syscall and exits 42",
                    "section headers (.text, .rodata, .symtab, .strtab, .shstrtab, .comment) not needed to run"]},
        {"id": "x02-libanswer-so", "kind": "elf", "file": "elf/x02-libanswer.so.1", "build": "elf_shared",
         "soname": "libanswer.so.1",
         "exports": [{"name": "answer", "code": "b82a000000c3", "returns": "answer() == 42"},
                     {"name": "add", "code": "8d0437c3", "returns": "add(2, 3) == 5"}],
         "covers": ["ELF64 x86-64 ET_DYN shared object that dlopen() loads: PT_LOAD RX and RW, PT_DYNAMIC, "
                    "PT_NOTE, PT_GNU_STACK",
                    ".dynsym and .dynstr with a SysV .hash table (no .gnu.hash), DT_SONAME, no relocations",
                    "a GNU build-id note (SHA-1 of the file with the note zeroed)"]},
        {"id": "x03-aarch64-exit0", "kind": "elf", "file": "elf/x03-aarch64-exit0", "build": "elf_aarch64",
         "covers": ["ELF64 AArch64 (EM_AARCH64) ET_EXEC: mov x0, #0; mov x8, #93; svc #0",
                    "64 KiB-aligned PT_LOAD, as arm64 kernels with 64K pages need"]},
        {"id": "x04-corpus-test-ko", "kind": "kmod", "file": "elf/x04-corpus_test.ko", "build": "kmod",
         "modinfo": [["license", "GPL"], ["description", "file-corpus TEST module (never load it)"],
                     ["author", "file-corpus"], ["name", "corpus_test"],
                     ["vermagic", "6.6.0-titanium SMP preempt mod_unload "]],
         "signer": "leaf",
         "covers": ["ELF64 x86-64 ET_REL relocatable kernel module: .modinfo key=value strings, "
                    ".gnu.linkonce.this_module, .symtab with init_module and cleanup_module, a relocation "
                    "section (.rela.gnu.linkonce.this_module) pointing at them",
                    "an appended module signature as scripts/sign-file writes it: CMS SignedData (no "
                    "certificates, no signed attributes, SHA-256 with RSA), struct module_signature with "
                    "id_type PKEY_ID_PKCS7, then the magic string \"~Module signature appended~\\n\""]},
        {"id": "p01-console-x64-exe", "kind": "pe", "file": "pe/p01-console-x64.exe", "build": "pe_exe",
         "imports": {"KERNEL32.dll": ["ExitProcess", "GetStdHandle", "WriteFile"]},
         "covers": ["PE32+ (x86-64) console executable: MS-DOS stub, COFF header, optional header with all 16 "
                    "data directories, .text, .rdata, .data",
                    "an import directory for KERNEL32.dll: import lookup table, IAT, hint/name entries",
                    "ASLR, high-entropy VA and NX flags; the optional-header checksum filled in"]},
        {"id": "p02-plugin-x86-dll", "kind": "pe", "file": "pe/p02-corpus_plugin.dll", "build": "pe_dll",
         "exports": ["add", "version", "#3", "GetTicks=KERNEL32.GetTickCount"],
         "covers": ["PE32 (i386) DLL: 32-bit optional header with BaseOfData",
                    "an export directory: two named exports, one exported only by ordinal (3), one forwarder "
                    "(GetTicks to KERNEL32.GetTickCount); ordinal base 1; names sorted",
                    "a base relocation table (.reloc) with HIGHLOW entries for an absolute pointer"]},
        {"id": "p03-bootx64-efi-signed", "kind": "pe", "file": "pe/p03-BOOTX64.EFI", "build": "pe_efi",
         "signer": "leaf",
         "covers": ["PE32+ EFI application (subsystem 10) as a UEFI loader at \\EFI\\BOOT\\BOOTX64.EFI: "
                    ".text, .data with a DIR64 relocation, .reloc",
                    "an Authenticode signature: WIN_CERTIFICATE (revision 2.0, PKCS_SIGNED_DATA) holding "
                    "SignedData with SpcIndirectDataContent (SPC_PE_IMAGE_DATA, SHA-256 of the image as "
                    "Authenticode defines it), signed attributes, the signing and root certificates",
                    "the certificate table is not part of the hash; the checksum covers it"]},
        {"id": "c01-test-root-ca-der", "kind": "x509", "file": "certs/c01-test-root-ca.der", "build": "cert_der",
         "cert": "root",
         "covers": ["X.509 v3 self-signed RSA-2048 CA certificate, DER: basicConstraints CA (critical), "
                    "keyUsage keyCertSign and cRLSign (critical), subjectKeyIdentifier; UTCTime validity"]},
        {"id": "c02-test-code-signing-pem", "kind": "x509", "file": "certs/c02-test-code-signing.pem",
         "build": "cert_pem", "cert": "leaf",
         "covers": ["X.509 v3 end-entity certificate issued by c01, PEM: extendedKeyUsage codeSigning, "
                    "authorityKeyIdentifier, a UTF8String OU with non-ASCII (Prüfung), a 6-byte serial"]},
        {"id": "c03-ca-bundle-pem", "kind": "pem-bundle", "file": "certs/c03-ca-bundle.pem", "build": "bundle",
         "covers": ["a PEM bundle as distributions ship them: # comments between blocks, the leaf with CRLF "
                    "line ends and the root with LF, base64 at 64 and 76 columns"]},
        {"id": "c04-chain-p7b", "kind": "pkcs7", "file": "certs/c04-chain.p7b", "build": "p7b",
         "covers": ["a degenerate PKCS#7 SignedData (certificates only, no signers), DER: the .p7b chain "
                    "format Windows exports"]},
        {"id": "c05-release-txt-p7s", "kind": "cms", "file": "certs/c05-release.txt.p7s", "build": "cms_detached",
         "signer": "leaf", "content_file": "certs/c05-release.txt",
         "covers": ["a detached CMS signature (DER) over c05-release.txt: signed attributes contentType, "
                    "signingTime and messageDigest; the signing certificate included"]},
        {"id": "c06-code-signing-p12", "kind": "pkcs12", "file": "certs/c06-test-code-signing.p12",
         "build": "p12", "password": "corpus-test", "iterations": 2048,
         "covers": ["PKCS#12 (PFX v3) with the leaf certificate, the root certificate and the leaf's private key "
                    "in an unencrypted keyBag (openssl pkcs12 -keypbe NONE -certpbe NONE); friendlyName and "
                    "localKeyID attributes; HMAC-SHA256 integrity MAC (PKCS#12 KDF), password corpus-test",
                    "the TEST key is public by construction (see source/make_sources.py)"]},
        {"id": "s01-minisign", "kind": "minisign", "file": "sig/s01-release.txt.minisig", "build": "minisign",
         "content_file": "sig/s01-release.txt", "pubkey_file": "sig/s01-minisign.pub", "prehashed": True,
         "trusted_comment": "timestamp:1767323046\tfile:s01-release.txt\thashed",
         "covers": ["a minisign signature (algorithm ED: Ed25519 over BLAKE2b-512 of the file) with its trusted "
                    "comment and global signature; the public key file (Ed, key id)"]},
        {"id": "s02-minisign-legacy", "kind": "minisign", "file": "sig/s02-release.txt.legacy.minisig",
         "build": "minisign", "content_file": "sig/s01-release.txt", "pubkey_file": "sig/s01-minisign.pub",
         "prehashed": False, "trusted_comment": "timestamp:1767323046\tfile:s01-release.txt",
         "covers": ["a legacy minisign signature (algorithm Ed: Ed25519 over the file itself), as minisign "
                    "before 0.10 wrote by default"]},
        {"id": "s03-signify", "kind": "signify", "file": "sig/s03-release.txt.sig", "build": "signify",
         "content_file": "sig/s01-release.txt", "pubkey_file": "sig/s03-signify.pub",
         "covers": ["an OpenBSD signify signature and public key: untrusted comment line, then base64 of "
                    "\"Ed\", the 8-byte key number and the Ed25519 signature or key"]},
    ],
}


def main() -> None:
    path = os.path.join(HERE, "spec.json")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(SPEC, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
