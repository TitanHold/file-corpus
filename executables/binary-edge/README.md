# Executables, certificates and signatures: edge cases with known content

16 items (20 files, 31 KB) covering the binary formats an OS build and a model-serving stack
handle: **ELF** (a static x86-64 executable that runs, a shared object that `dlopen()` loads, an
AArch64 executable, a kernel module with an appended **module signature**), **PE/COFF** (a PE32+
console executable with imports, a PE32 DLL with exports and a forwarder, an **Authenticode-signed
EFI application**), **X.509** certificates in DER and PEM, a PEM bundle, a PKCS#7 `.p7b` chain, a
detached **CMS** signature, a **PKCS#12** file, and **minisign** and **signify** Ed25519 signatures.
They were chosen from what [TitaniumOS](https://titaniumos.org) builds and ships (signed kernel
modules, a signed `\EFI\BOOT\BOOTX64.EFI`, release files with detached signatures) and what
[guap-ai](https://github.com/adpaolucci/guap-ai)'s local stack runs and downloads (x86-64 ELF and
PE binaries such as `llama-server`, shared libraries, signed release artefacts).

`manifest.json` records what every file is meant to contain, so a reader can be checked against it:
for ELF the type, machine, entry point, program and section headers, every symbol, what the code
does (the message x01 writes and its exit code, what x02's exports return), the SONAME, build id,
`.modinfo` strings and relocations; for PE the headers, checksum, sections with their hashes,
imports, exports by ordinal and name, forwarders and base relocations; for certificates the serial,
names, validity, extensions and key; for every signature which bytes it covers, which certificate or
key signs it, and the digest it carries.

## Source and licence

- **Content:** synthetic, written for this corpus in `source/make_sources.py`. The machine code is a
  few hand-assembled instructions (write a line and exit, return 42, add two numbers, return
  `EFI_SUCCESS`); nothing here does anything else.
- **Keys: TEST ONLY.** The two RSA-2048 keys and two Ed25519 keys are derived from fixed seeds written
  in `source/make_sources.py`, so anyone can recompute the private keys. They protect nothing.
  Every certificate's subject says `TEST` and `NOT TRUSTED`; never add them to a trust store, a
  UEFI `db` or a kernel keyring. The leaf's private key is inside `c06` (unencrypted bags, password
  `corpus-test`); no PEM private key file is shipped.
- **Licence:** MIT, as the rest of this repository.

## What the files exercise

### ELF (`formats/elf/`)

| File | Covers |
| --- | --- |
| `x01-static-exit42` | ELF64 x86-64 `ET_EXEC`, static, no interpreter: one `PT_LOAD` and `PT_GNU_STACK`; writes `hello from the binary-edge corpus` with the `write` syscall and exits 42; `.text`, `.rodata`, `.comment`, `.symtab` with a `STT_FILE` symbol; executable bit set |
| `x02-libanswer.so.1` | ELF64 x86-64 `ET_DYN` that `dlopen()` loads: RX and RW `PT_LOAD`, `PT_DYNAMIC`, `PT_NOTE`, `PT_GNU_STACK`; `.dynsym` and `.dynstr` found through a SysV `.hash` table (no `.gnu.hash`), `DT_SONAME`, no relocations; `answer()` returns 42 and `add(a, b)` adds; a GNU build id that is the SHA-1 of the file with the id zeroed |
| `x03-aarch64-exit0` | ELF64 AArch64 `ET_EXEC` (`mov x0, #0; mov x8, #93; svc #0`) with a 64 KiB-aligned `PT_LOAD`, no symbols |
| `x04-corpus_test.ko` | ELF64 x86-64 `ET_REL` kernel module: `.modinfo` (license, description, author, name, vermagic), `.gnu.linkonce.this_module` with `.rela` entries for `init_module` and `cleanup_module`; an appended signature as `scripts/sign-file` writes it: CMS SignedData with no certificates and no signed attributes (SHA-256, RSA), `struct module_signature` with `id_type` `PKEY_ID_PKCS7`, and `~Module signature appended~\n` |

### PE/COFF (`formats/pe/`)

| File | Covers |
| --- | --- |
| `p01-console-x64.exe` | PE32+ x86-64 console executable: MS-DOS stub, COFF header, all 16 data directories, `.text` and `.rdata`; an import directory for `KERNEL32.dll` (lookup table, IAT, hint/name entries) and code that calls `GetStdHandle`, `WriteFile` and `ExitProcess` through it; ASLR, high-entropy VA and NX; checksum filled in |
| `p02-corpus_plugin.dll` | PE32 i386 DLL (32-bit optional header with `BaseOfData`): an export directory with two named exports, one exported only by ordinal, a forwarder (`GetTicks` to `KERNEL32.GetTickCount`), names sorted for binary search; a `.reloc` block with a `HIGHLOW` entry for an absolute pointer and an `ABSOLUTE` padding entry |
| `p03-BOOTX64.EFI` | PE32+ EFI application (subsystem 10) with `.text`, `.data` holding a pointer fixed up by a `DIR64` relocation, and `.reloc`; **Authenticode**: a `WIN_CERTIFICATE` (revision 2.0, `PKCS_SIGNED_DATA`) at the end of the file, 8-byte aligned, holding SignedData with `SpcIndirectDataContent` (`SPC_PE_IMAGE_DATA`, the SHA-256 image digest that leaves out the checksum, the certificate table entry and the table), signed attributes (contentType, SpcSpOpusInfo, SpcStatementType, messageDigest over the content without its tag and length), the signing and root certificates; the checksum covers the table |

### Certificates and signatures (`formats/certs/`, `formats/sig/`)

| File | Covers |
| --- | --- |
| `c01-test-root-ca.der` | X.509 v3 self-signed RSA-2048 CA, DER: basicConstraints CA and keyUsage keyCertSign and cRLSign (both critical), subjectKeyIdentifier; UTCTime validity |
| `c02-test-code-signing.pem` | X.509 v3 end-entity certificate issued by `c01`, PEM: extendedKeyUsage codeSigning, authorityKeyIdentifier, a UTF8String OU with non-ASCII (`Prüfung und Signatur`), a 6-byte serial |
| `c03-ca-bundle.pem` | a PEM bundle as distributions ship them: `#` comments between blocks, the leaf with CRLF line ends at 76 columns, the root with LF at 64 |
| `c04-chain.p7b` | a degenerate PKCS#7 SignedData (certificates only, no signers), DER: byte for byte what `openssl crl2pkcs7 -nocrl -certfile c03-ca-bundle.pem -outform DER` writes |
| `c05-release.txt.p7s` | a detached CMS signature over `c05-release.txt`: signed attributes contentType, signingTime and messageDigest, the signing certificate included |
| `c06-test-code-signing.p12` | PKCS#12 (PFX v3): the leaf and root certificates and the leaf's private key in an unencrypted keyBag (as `openssl pkcs12 -keypbe NONE -certpbe NONE` writes), friendlyName and localKeyID attributes, an HMAC-SHA256 integrity MAC with the PKCS#12 key derivation (password `corpus-test`, 2,048 iterations) |
| `s01-release.txt.minisig` | a minisign signature, algorithm `ED` (Ed25519 over the BLAKE2b-512 of the file), with its trusted comment and global signature; `s01-minisign.pub` is the public key file |
| `s02-release.txt.legacy.minisig` | a legacy minisign signature, algorithm `Ed` (Ed25519 over the file itself), as minisign before 0.10 wrote by default |
| `s03-release.txt.sig` | an OpenBSD signify signature and its public key `s03-signify.pub`: an untrusted comment line, then base64 of `Ed`, the 8-byte key number and the signature or key |

**Not covered yet:** ELF with `.gnu.hash`, symbol versioning, TLS, relocations to apply, DWARF or
compressed sections, 32-bit and big-endian ELF, core dumps; a module with `__versions` or a
`PKEY_ID_PKCS7` signature that uses a subjectKeyIdentifier; PE resources (`.rsrc`, version info,
icons, manifests), a Rich header, delay-load imports, TLS callbacks, CLR (.NET) headers, ARM64 and
ARM64EC PE; nested Authenticode signatures, RFC 3161 or Authenticode timestamps, page hashes,
catalog (`.cat`) files; ECDSA and RSA-PSS keys; encrypted PKCS#12 bags (PBES2 with AES); PEM
private keys; OpenPGP signatures and keys; SSH keys and SSH signatures; Mach-O and WebAssembly.
Additions are welcome: append a case to `source/make_sources.py`.

## Formats

| Path in `formats/` | Format | How it was produced | Independent of the tool under test |
| --- | --- | --- | --- |
| `elf/` | ELF | `build_corpus.py`, from the System V gABI, the x86-64 and AArch64 psABIs and the kernel's `scripts/sign-file.c` | **spec-built** (no compiler or linker) |
| `pe/` | PE/COFF, Authenticode | `build_corpus.py`, from Microsoft's PE format documentation and the Windows Authenticode PE Signature Format | **spec-built** (no linker, no signtool) |
| `certs/` | X.509, PKCS#7/CMS, PKCS#12, PEM | `build_corpus.py`, from RFC 5280, RFC 5652, RFC 7292, RFC 7468 and RFC 8017 (RSA PKCS#1 v1.5 written here) | **spec-built** (no openssl) |
| `sig/` | minisign, signify | `build_corpus.py`, from the minisign and signify file formats and RFC 8032 (Ed25519 written here) | **spec-built** |

RSA PKCS#1 v1.5 and Ed25519 signatures are deterministic, so every file is byte-identical on every
platform and Python version.

## Files

- `manifest.json`: counts per kind, then one entry per item: `id`, `kind`, `file`, `covers`, `bytes`,
  `sha256`, `other_files` (a signed file or public key that goes with it) and the details above.
- `source/make_sources.py`: the test keys (derived from seeds), certificates and items as Python data;
  writes `source/spec.json`. To add a case, append it there and run
  `python3 source/make_sources.py && python3 build_corpus.py && python3 verify_corpus.py`.
- `build_corpus.py`: rebuilds `formats/` and `manifest.json` from `source/spec.json` (Python 3.12+,
  standard library only).
- `verify_corpus.py`: reads every file back with its own readers, sharing no code with the builder:
  ELF (headers, symbols, `DT_HASH` lookups, notes, relocations, the code's effect), the module
  signature trailer, PE/COFF (checksum, imports, exports and forwarders, base relocations, the
  calls through the IAT), Authenticode, DER, X.509 (every extension, the issuer's signature), CMS,
  PKCS#12 (its MAC and the key against the certificate), RSA verification and its own Ed25519
  verification. Prints `ALL OK` in under a second.
- `crosscheck_tools.py`: optional, not run in CI. Runs x01, loads x02 with `ctypes`, and checks the
  files with readelf, objdump, file, openssl and the Python cryptography package.

## How it was generated

1. Wrote the keys, certificates and items as data in `source/make_sources.py`.
2. Wrote each format from its specification in `build_corpus.py`.
3. Wrote the verifier, then flipped random bits in the non-zero bytes of every file (with the file
   hash check bypassed, so only the readers could notice): 5,760 flips over three seeds, all caught.
   The first runs missed flips in fields the reader did not compare (section header offsets,
   `p_paddr`, comment lines, the NULL parameters of algorithm identifiers, outer SEQUENCE tags);
   the reader now checks them.
4. Cross-checked (December 2026), with `crosscheck_tools.py`: x01 runs and prints its line and exits
   42; x02 loads with `dlopen()` and `answer()` and `add(2, 3)` return 42 and 5; `readelf -a` reads
   all four ELF files without a warning; `objdump -p` reads the imports, exports, forwarder,
   relocations, checksum, EFI subsystem and security directory of the PE files; `openssl verify`
   accepts `c02` against `c01`; `openssl cms -verify` accepts `c05` and the module signature of
   `x04`; `openssl pkcs12 -info` reads `c06` and its MAC; cryptography verifies the chain, loads
   `c06`, parses the Authenticode certificates as strict DER and verifies the Authenticode RSA
   signature and the three Ed25519 signatures; `file` names every executable correctly. Not
   available where this was built, and worth running next: `osslsigncode verify` or
   `sbverify --cert c02` on `p03`, `signtool verify /pa` and running `p01` on Windows, `minisign -V`
   and `signify -V`, `modinfo` on `x04`, and booting `p03` in a UEFI VM with `c01` enrolled.
5. Built with Python 3.12 and 3.13 and compared hashes: identical.

## Reader behaviour it shows

- **openssl and DER SET ordering:** `openssl crl2pkcs7` writes the certificates of a `.p7b` in file
  order (here leaf, then root), but DER requires a SET OF in sorted order. The Python cryptography
  package parses `c04` only after falling back to BER, with a warning that this will become an
  error. The SignedData in `p03`, `c05` and `x04` is sorted, and parses as strict DER.
- **Authenticode is PKCS#7 1.5, not CMS:** its content is the `SpcIndirectDataContent` SEQUENCE
  itself, where CMS requires an OCTET STRING, and its messageDigest covers that SEQUENCE's value
  without the tag and length. `openssl cms -verify` cannot parse `p03`'s signature at all ("wrong
  tag ... Field=eContent"); `openssl smime -verify -noverify` parses it and reports "digest
  failure". Both are expected for a valid Authenticode signature; use an Authenticode verifier.
- **Executable bit:** `x01` and `x03` are committed with mode 755. A Windows checkout drops it; the
  verifier checks it only on POSIX systems.
