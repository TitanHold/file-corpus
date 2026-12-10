#!/usr/bin/env python3
"""
make_sources.py: write the hand-specified disk images of the disk-edge corpus to
source/spec.json.

spec.json is what every image is written from, and the ground truth: which files each
filesystem is *meant* to hold (path, type, mode, owner, times, content, link target, device
numbers, extended attributes), which partitions each disk has, and which disk each virtual
disk file holds. Readers are checked against these intentions.

Usage:  python3 source/make_sources.py   (rewrites source/spec.json)

Content is synthetic. File contents are small recipes ("text", "pattern", "zeros") that
build_corpus.py expands. The trees are modelled on what TitaniumOS images hold (a ChromiumOS
style rootfs with /etc/lsb-release, Upstart overrides, SELinux labels; a stateful partition; an
EFI system partition) but every file is made up.
"""

from __future__ import annotations

import json
import os
from typing import Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))
T0 = 1767323046  # 2026-01-02T03:04:06Z (even, so FAT's 2-second resolution holds it)


def text(s: str) -> Dict:
    return {"text": s}


def pattern(n: int, seed: int) -> Dict:
    """n bytes: (i * 131 + seed * 17 + i // 251) mod 256, so no 1 KiB block repeats another."""
    return {"pattern": n, "seed": seed}


def F(path: str, content: Dict, mode: int = 0o644, uid: int = 0, gid: int = 0, mtime: int = T0, **kw) -> Dict:
    return {"path": path, "type": "file", "content": content, "mode": mode, "uid": uid, "gid": gid,
            "mtime": mtime, **kw}


def D(path: str, mode: int = 0o755, uid: int = 0, gid: int = 0, mtime: int = T0, **kw) -> Dict:
    return {"path": path, "type": "dir", "mode": mode, "uid": uid, "gid": gid, "mtime": mtime, **kw}


def SYM(path: str, target: str, mtime: int = T0, **kw) -> Dict:
    return {"path": path, "type": "symlink", "target": target, "mode": 0o777, "uid": 0, "gid": 0,
            "mtime": mtime, **kw}


def HARD(path: str, target: str) -> Dict:
    return {"path": path, "type": "hardlink", "target": target}


def DEV(path: str, kind: str, major: int, minor: int, mode: int = 0o666) -> Dict:
    return {"path": path, "type": kind, "major": major, "minor": minor, "mode": mode, "uid": 0, "gid": 0,
            "mtime": T0}


def FIFO(path: str) -> Dict:
    return {"path": path, "type": "fifo", "mode": 0o600, "uid": 0, "gid": 0, "mtime": T0}


LSB = ("CHROMEOS_RELEASE_NAME=Chromium OS\nCHROMEOS_RELEASE_BOARD=amd64-titanium\n"
       "CHROMEOS_RELEASE_VERSION=16100.0.2026_12_10_0000\nCHROMEOS_RELEASE_TRACK=testimage-channel\n")
OS_RELEASE = ("NAME=TitaniumOS (corpus sample)\nID=chromiumos\nID_LIKE=chromiumos\n"
              "HOME_URL=https://example.invalid/\nBUILD_ID=2026.12.10.0\n")
SELINUX = "security.selinux"

# ---------------------------------------------------------------- ext2 rootfs (ROOT-A)

ROOTFS: List[Dict] = [
    D("etc/"), D("etc/init/"), D("usr/"), D("usr/lib64/"), D("dev/"), D("var/"), D("opt/"),
    D("opt/google/"), D("opt/google/chrome/"), D("tmp/", mode=0o1777),
    F("etc/lsb-release", text(LSB), xattrs={SELINUX: "u:object_r:cros_conf_file:s0\0"}),
    F("etc/os-release", text(OS_RELEASE), xattrs={SELINUX: "u:object_r:cros_conf_file:s0\0"}),
    F("etc/init/shill.override", text("# hardened_malloc guard slabs need address space\nlimit as unlimited unlimited\n")),
    F("etc/init/cras.override", text("limit as unlimited unlimited\n")),
    F("etc/sysctl.d/99-titaniumos-kspp.conf", text("vm.max_map_count = 1048576\nkernel.kptr_restrict = 2\n")),
    F("usr/lib64/libhardened_malloc.so", pattern(275000, 1), mode=0o755,
      xattrs={SELINUX: "u:object_r:cros_system_lib:s0\0"}),
    F("opt/google/chrome/resources.pak", pattern(3000, 2)),
    F("etc/empty-file", text("")),
    F("etc/setuid-helper", text("#!/bin/sh\necho setuid\n"), mode=0o4755),
    F("var/owned-by-chronos", text("uid 1000, gid 1000\n"), uid=1000, gid=1000, mode=0o600),
    SYM("lib64", "usr/lib64"),
    SYM("etc/localtime", "/usr/share/zoneinfo/" + "America/Toronto/" * 4 + "really-long-target-over-60-bytes"),
    SYM("etc/dangling", "/does/not/exist"),
    HARD("etc/os-release.hardlink", "etc/os-release"),
    DEV("dev/null", "chardev", 1, 3),
    DEV("dev/loop0", "blockdev", 7, 0, mode=0o660),
    FIFO("dev/initctl"),
    F("etc/sparse.bin", {"sparse": 40960, "chunks": [[0, text("head")], [30720, text("tail at 30 KiB")]]}),
    F("etc/café-日本.txt", text("UTF-8 file name\n")),
    F("etc/" + "n" * 255, text("255-byte name\n")),
]

# ---------------------------------------------------------------- ext4 stateful

STATEFUL: List[Dict] = [
    D("home/"), D("home/chronos/", uid=1000, gid=1000), D("home/.shadow/", mode=0o711),
    D("var/"), D("var/log/"), D("unencrypted/"), D("dev_image/"),
    F("home/.shadow/encrypted.key", pattern(48, 3), mode=0o600),
    F("var/log/messages", text("".join(
        f"2026-12-10T00:00:{s:02d}.000000Z INFO kernel: [ {s}.000000] corpus line {s}\n" for s in range(40)))),
    F("unencrypted/preserve.bin", pattern(70000, 4)),
    F("unencrypted/fallocated.bin", {"zeros": 8192}, fallocate=True),
    F("home/chronos/Local State", text("{\"browser\":{\"enabled_labs_experiments\":[]}}\n"), uid=1000, gid=1000),
    F("dev_image/xattr-in-inode", text("x\n"), xattrs={"user.titaniumos.note": "kept in the inode body"}),
    SYM("var/lock", "/run/lock"),
] + [F(f"var/log/many/entry-{k:03d}.log", text(f"log {k}\n")) for k in range(60)]

# ---------------------------------------------------------------- FAT trees

ESP: List[Dict] = [
    D("EFI/"), D("EFI/BOOT/"), D("syslinux/"),
    F("EFI/BOOT/grub.cfg", text("set default=0\nset timeout=0\nmenuentry \"TitaniumOS\" {\n  linux /syslinux/vmlinuz.A "
                                "root=PARTUUID=9d2b1a6c-0000-4c4b-8a3e-000000000003 lockdown=confidentiality\n}\n")),
    F("EFI/BOOT/BOOTX64.EFI.placeholder", text("placeholder: not an EFI binary\n")),
    F("syslinux/vmlinuz.A", pattern(20000, 5)),
    F("syslinux/root.A.cfg", text("label chromeos-vusb.A\n  kernel vmlinuz.A\n")),
    F("README.TXT", text("8.3 name, upper case\r\n")),
    F("lower.txt", text("all lower case: stored as LOWER.TXT with the NT lower-case flags, no LFN\n")),
    F("Mixed Case Long Name.txt", text("needs long file name entries\n")),
    F("café 日本.txt", text("non-ASCII long name\n")),
    F("empty.dat", text("")),
    F("a.very.many.dots.name", text("dots\n")),
]

FAT_FRAGMENTED = "syslinux/vmlinuz.A"  # its clusters are written out of order

GPT_TYPES = {
    "chromeos-kernel": "FE3A2A5D-4F32-41A7-B725-ACCC3285A309",
    "chromeos-rootfs": "3CB8E202-3B7E-47DD-8A3C-7FF2A13CFCEC",
    "chromeos-reserved": "2E0A753D-9E48-43B0-8337-B15192CB1B5E",
    "chromeos-firmware": "CAB6E88E-ABF3-4102-A07A-D4BB9BE3C1D3",
    "basic-data": "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7",
    "efi-system": "C12A7328-F81F-11D2-BA4B-00A0C93EC93B",
    "linux-data": "0FC63DAF-8483-4772-8E79-3D69D8477DE4",
}


def part_guid(n: int) -> str:
    return f"9D2B1A6C-0000-4C4B-8A3E-{n:012X}"


def kern_attrs(priority: int, tries: int, successful: int) -> int:
    return (priority << 48) | (tries << 52) | (successful << 56)


SPEC = {
    "filesystems": [
        {"id": "e01-ext2-rootfs", "file": "fs/e01-ext2-rootfs.img", "fs": "ext2", "blocks": 512, "block_size": 1024,
         "inodes": 64, "label": "ROOT-A", "uuid": "1b4e28ba-2fa1-11d2-883f-0016d3cca427",
         "covers": ["ext2 revision 1, 1 KiB blocks, one block group, 256-byte inodes",
                    "direct, single-indirect and double-indirect block maps (a 275,000-byte file)",
                    "a sparse file (holes before, between and after data)",
                    "fast symlink (target in the inode) and slow symlink (target in a block); dangling link",
                    "hard link (link count 2), character and block devices, FIFO, setuid and sticky modes",
                    "security.selinux labels in an extended-attribute block shared by two inodes (refcount 2)",
                    "UTF-8 and 255-byte names; uid/gid 1000",
                    "a read-only ChromiumOS-style rootfs like TitaniumOS's ROOT-A"],
         "tree": ROOTFS},
        {"id": "e02-ext4-stateful", "file": "fs/e02-ext4-stateful.img", "fs": "ext4", "blocks": 1024, "block_size": 1024,
         "inodes": 128, "label": "STATE", "uuid": "6f1d5c0e-8b7a-4c2d-9e3f-0a1b2c3d4e5f",
         "covers": ["ext4 with extents, metadata_csum (CRC32C on superblock, group descriptor, bitmaps, inodes,"
                    " directory blocks and the xattr block), flex_bg, huge_file, dir_nlink, extra_isize",
                    "extent trees of depth 0 with several extents per file; an unwritten (fallocated) extent",
                    "a directory spanning three blocks (60 entries), each block ending in a checksum tail",
                    "an extended attribute stored in the inode body (after i_extra_isize)",
                    "nanosecond timestamps and creation time in the extra inode fields",
                    "a stateful partition like TitaniumOS's STATE"],
         "tree": STATEFUL},
        {"id": "f01-fat12-esp", "file": "fs/f01-fat12-esp.img", "fs": "fat12", "sectors": 512, "cluster_sectors": 1,
         "label": "EFI-SYSTEM", "serial": "0x5A1E0001",
         "covers": ["FAT12 (1.5-byte FAT entries straddling byte boundaries), 512-byte clusters",
                    "an EFI system partition tree; long file names (VFAT LFN) with checksums, including"
                    " non-ASCII; an 8.3 name; an all-lower-case name stored with the NT case flags",
                    "a fragmented file (clusters out of order); an empty file (start cluster 0);"
                    " a deleted entry (0xE5) whose data is still on disk; a volume label entry"],
         "tree": ESP},
        {"id": "f02-fat16", "file": "fs/f02-fat16.img", "fs": "fat16", "sectors": 4400, "cluster_sectors": 1,
         "label": "FAT16", "serial": "0x5A1E0002",
         "covers": ["FAT16 at the smallest size that is FAT16 by the cluster-count rule (4,085 clusters or more)",
                    "the same tree as f01"],
         "tree": ESP},
        {"id": "f03-fat32", "file": "fs/f03-fat32.img.zst", "fs": "fat32", "sectors": 67000, "cluster_sectors": 1,
         "label": "FAT32", "serial": "0x5A1E0003", "zstd": True,
         "covers": ["FAT32 (65,525 clusters or more): FSInfo sector, backup boot sector at sector 6, root"
                    " directory as a cluster chain", "stored Zstandard-compressed (RLE blocks for the empty"
                    " space), as TitaniumOS ships images; decompresses to a 34,304,000-byte image"],
         "tree": ESP},
    ],
    "squashfs": [
        {"id": "q01-squashfs-gzip-rootfs", "file": "fs/q01-squashfs-gzip-rootfs.sqfs", "compression": "gzip",
         "block_size": 4096, "flags": ["DUPLICATES", "EXPORTABLE"],
         "covers": ["squashfs 4.0 with gzip (zlib streams): the same tree as e01, as a read-only rootfs is often "
                    "shipped", "compressed inode, directory, fragment, export, id and xattr tables; data blocks "
                    "compressed or stored, whichever is smaller (bit 24 of the size word)",
                    "tails of files packed into fragment blocks; whole-zero blocks stored as sparse (size 0)",
                    "basic and extended inodes: extended for the hard-linked file (nlink 2) and the files with "
                    "security.selinux labels; one xattr set shared by two inodes",
                    "devices (new_encode_dev numbers), a FIFO, fast and long symlinks, a 255-byte name, an "
                    "export (NFS lookup) table; inodes numbered children-first, root last, as mksquashfs does"],
         "tree": ROOTFS},
        {"id": "q02-squashfs-zstd-nofrag", "file": "fs/q02-squashfs-zstd-nofrag.sqfs", "compression": "zstd",
         "block_size": 65536,
         "flags": ["UNCOMPRESSED_INODES", "UNCOMPRESSED_FRAGMENTS", "NO_FRAGMENTS", "NO_XATTRS", "UNCOMPRESSED_IDS"],
         "covers": ["squashfs with zstd, 64 KiB blocks, no fragments (a file's tail is a short last block), no "
                    "xattr table, uncompressed metadata (bit 15 of every metadata header)",
                    "zstd frames that are a single RLE block for a block of one repeated byte; other blocks stored",
                    "an empty directory (listing size 3), a file of exactly two blocks, an empty file"],
         "tree": [D("data/"), D("empty-dir/"),
                  F("data/fill-aa.bin", {"fill": 131072, "byte": 0xAA}),
                  F("data/pattern.bin", pattern(100000, 7)),
                  F("data/exact-two-blocks.bin", pattern(131072, 8)),
                  F("data/empty", text("")),
                  F("README", text("squashfs without fragments\n")),
                  SYM("data/link", "pattern.bin")]},
    ],
    "iso9660": [
        {"id": "o01-iso9660-installer", "file": "iso/o01-iso9660-installer.iso",
         "volume_id": "TITANIUMOS_INSTALL", "joliet_volume_id": "TitaniumOS-USB", "system_id": "LINUX",
         "publisher": "FILE-CORPUS DISK-EDGE (SYNTHETIC)", "preparer": "BUILD_CORPUS.PY",
         "application": "FILE-CORPUS SPEC-BUILT ISO 9660", "mbr_signature": 0x7A1C0D15,
         "covers": ["an installer-style hybrid ISO: ISO 9660 level 1 names (8.3, upper case, ';1') in the primary "
                    "tree, L and M path tables, both-endian fields, 2048-byte sectors",
                    "Rock Ridge (RRIP 1.10, as genisoimage -R writes): SP and ER in the root, PX, TF, NM, SL with "
                    "ROOT, CURRENT and PARENT components; a continuation area (CE) for the root's ER and for a name "
                    "too long for the directory record",
                    "Joliet (UCS-2, level 3 escape %/E) with names up to 64 characters; a longer name cut to 64; "
                    "symbolic links left out of Joliet, as genisoimage does",
                    "El Torito: boot record, validation entry with checksum, a BIOS no-emulation default entry, an "
                    "EFI section (platform 0xEF) whose image is f01 (the FAT12 ESP); boot catalog visible as "
                    "boot/boot.cat",
                    "an isohybrid-style MBR in the system area: partition 1 (0x17) the whole image, partition 2 "
                    "(0xEF) the EFI image, so a USB stick written from it boots on UEFI",
                    "8.3 name collisions, a hard link (two records, one extent, nlink 2), empty files at extent 0, "
                    "q01 (squashfs) nested as the live rootfs"],
         "boot": {"catalog": "boot/boot.cat", "catalog_id": "TITANIUMOS CORPUS", "bios": "boot/isolinux.bin",
                  "bios_load_sectors": 4, "efi": "boot/efi.img"},
         "tree": [D("boot/"), D("boot/grub/"), D("docs/"), D("docs/licenses/"), D("live/"),
                  F("boot/boot.cat", {"boot_catalog": True}, mode=0o444),
                  F("boot/isolinux.bin", text("placeholder for a BIOS boot loader: not executable code\n" * 40)),
                  F("boot/efi.img", {"image": "f01-fat12-esp"}),
                  F("boot/grub/grub.cfg", text("set timeout=5\nmenuentry 'TitaniumOS live (corpus sample)' {\n"
                                               "  linux /live/vmlinuz root=live:LABEL=TITANIUMOS_INSTALL\n}\n")),
                  F("live/rootfs.sqfs", {"image": "q01-squashfs-gzip-rootfs"}),
                  F("live/vmlinuz", pattern(70000, 12)),
                  F("README.TXT", text("TitaniumOS installer image (synthetic corpus sample).\r\n"), mode=0o444),
                  HARD("docs/readme-copy.txt", "README.TXT"),
                  F("docs/Release notes \u2013 TitaniumOS 2026.txt", text("Release notes: nothing real here.\n")),
                  F("docs/" + "a-very-long-file-name-" * 6 + "end.md", text("# long name\n")),
                  F("docs/notes-one.txt", text("one\n")),
                  F("docs/notes-two.txt", text("two\n")),
                  F("docs/archive.tar.gz.sig", text("not a real signature\n")),
                  F("docs/empty.txt", text("")),
                  F("docs/licenses/LICENSE", text("MIT License (corpus sample)\n"), uid=1000, gid=1000),
                  SYM("latest.sqfs", "live/rootfs.sqfs"),
                  SYM("docs/abs-link", "/usr/share/doc"),
                  SYM("docs/dotdot", "../live/./rootfs.sqfs")]},
    ],
    "disks": [
        {"id": "i01-chromeos-gpt", "file": "disk/i01-chromeos-gpt.bin", "sectors": 8192, "sector_size": 512,
         "scheme": "gpt", "disk_guid": "9D2B1A6C-0000-4C4B-8A3E-0000000000D1",
         "covers": ["the 12-partition ChromiumOS GPT layout TitaniumOS images use: STATE p1, KERN-A/B/C,"
                    " ROOT-A/B/C, OEM, two reserved, RWFW, EFI-SYSTEM p12; partition numbers not in disk order",
                    "ChromeOS kernel partition attributes (priority bits 48-51, tries 52-55, successful 56)",
                    "protective MBR, primary and backup GPT with CRC32s; 1-sector placeholder partitions",
                    "ROOT-A holds e01 (ext2), STATE holds e02 (ext4), EFI-SYSTEM holds f01 (FAT12)",
                    "ROOT-B is all zeros (so the virtual disk formats below can leave it unallocated)"],
         "partitions": [
             {"number": 1, "name": "STATE", "type": "basic-data", "start": 2048, "sectors": 2048, "content": "e02-ext4-stateful"},
             {"number": 2, "name": "KERN-A", "type": "chromeos-kernel", "start": 64, "sectors": 64,
              "attributes": kern_attrs(15, 0, 1), "content": {"text": "KERN-A placeholder: no vboot keyblock\n"}},
             {"number": 3, "name": "ROOT-A", "type": "chromeos-rootfs", "start": 1024, "sectors": 1024, "content": "e01-ext2-rootfs"},
             {"number": 4, "name": "KERN-B", "type": "chromeos-kernel", "start": 128, "sectors": 64,
              "attributes": kern_attrs(0, 15, 0)},
             {"number": 5, "name": "ROOT-B", "type": "chromeos-rootfs", "start": 4096, "sectors": 2048},
             {"number": 6, "name": "KERN-C", "type": "chromeos-kernel", "start": 192, "sectors": 1},
             {"number": 7, "name": "ROOT-C", "type": "chromeos-rootfs", "start": 193, "sectors": 1},
             {"number": 8, "name": "OEM", "type": "linux-data", "start": 256, "sectors": 64},
             {"number": 9, "name": "reserved", "type": "chromeos-reserved", "start": 320, "sectors": 1},
             {"number": 10, "name": "reserved", "type": "chromeos-reserved", "start": 321, "sectors": 1},
             {"number": 11, "name": "RWFW", "type": "chromeos-firmware", "start": 384, "sectors": 64},
             {"number": 12, "name": "EFI-SYSTEM", "type": "efi-system", "start": 448, "sectors": 512,
              "attributes": 1 << 2, "content": "f01-fat12-esp"},
         ]},
        {"id": "i02-mbr-logical", "file": "disk/i02-mbr-logical.img", "sectors": 8192, "sector_size": 512,
         "scheme": "mbr", "disk_signature": "0x7A11C0DE",
         "covers": ["classic MBR: a bootable primary (0x80), an extended partition (0x0F) holding two logical"
                    " partitions linked by EBRs, a Linux swap-type primary; CHS fields from a 255-head,"
                    " 63-sector geometry", "the second half of the disk is unpartitioned zeros"],
         "partitions": [
             {"number": 1, "type_id": 0x0C, "bootable": True, "start": 64, "sectors": 512, "content": {"text": "partition 1\n"}},
             {"number": 2, "type_id": 0x0F, "start": 576, "sectors": 2048, "extended": True},
             {"number": 3, "type_id": 0x82, "start": 2624, "sectors": 512, "content": {"text": "partition 3 (swap type)\n"}},
             {"number": 5, "type_id": 0x83, "logical": True, "start": 640, "sectors": 512, "content": {"text": "logical 5\n"}},
             {"number": 6, "type_id": 0x07, "logical": True, "start": 1216, "sectors": 512, "content": {"text": "logical 6\n"}},
         ]},
        {"id": "i03-gpt-4k-sectors", "file": "disk/i03-gpt-4k-sectors.img", "sectors": 64, "sector_size": 4096,
         "scheme": "gpt", "disk_guid": "9D2B1A6C-0000-4C4B-8A3E-0000000000D3",
         "covers": ["GPT on 4096-byte logical sectors (4Kn): header at byte 4096, entries at byte 8192, only"
                    " 4 sectors of entries; a reader that assumes 512-byte sectors finds nothing",
                    "partition names using the full 36 UTF-16 code units, and a non-BMP character (surrogate pair)"],
         "partitions": [
             {"number": 1, "name": "data-\U0001F600", "type": "linux-data", "start": 8, "sectors": 16,
              "content": {"text": "4Kn partition 1\n"}},
             {"number": 2, "name": "abcdefghijklmnopqrstuvwxyz0123456789", "type": "basic-data", "start": 24, "sectors": 8,
              "content": {"text": "4Kn partition 2\n"}},
         ]},
        {"id": "i04-gpt-primary-corrupt", "file": "disk/i04-gpt-primary-corrupt.img", "sectors": 2048, "sector_size": 512,
         "scheme": "gpt", "disk_guid": "9D2B1A6C-0000-4C4B-8A3E-0000000000D4", "corrupt_primary": True,
         "covers": ["the primary GPT header's CRC32 is wrong (one byte of its disk GUID changed after the CRC"
                    " was computed); the backup header and entries at the end are intact. A reader must fall"
                    " back to the backup, as the UEFI spec requires"],
         "partitions": [
             {"number": 1, "name": "only", "type": "linux-data", "start": 64, "sectors": 1024,
              "content": {"text": "found through the backup GPT\n"}},
         ]},
    ],
    "virtual": [
        {"id": "v01-fixed-vhd", "file": "vdisk/v01-fixed.vhd", "kind": "vhd-fixed", "disk": "i02-mbr-logical",
         "covers": ["fixed VHD: the raw disk followed by a 512-byte 'conectix' footer (big-endian fields,"
                    " one's-complement checksum, CHS geometry from the spec's algorithm)"]},
        {"id": "v02-dynamic-vhd", "file": "vdisk/v02-dynamic.vhd", "kind": "vhd-dynamic", "disk": "i02-mbr-logical",
         "covers": ["dynamic VHD: footer copy at 0, 'cxsparse' dynamic header, BAT with 0xFFFFFFFF for the"
                    " unallocated second block, a 2 MiB block with its 512-byte sector bitmap, footer at the end"]},
        {"id": "v03-dynamic-vhdx", "file": "vdisk/v03-dynamic.vhdx", "kind": "vhdx", "disk": "i01-chromeos-gpt",
         "covers": ["VHDX as Hyper-V and qemu-img write it: 'vhdxfile' identifier, two headers and two region"
                    " tables with CRC32C, an empty 1 MiB log, metadata region (file parameters, virtual disk"
                    " size, 512-byte logical / 4096-byte physical sectors, page 83 data), BAT",
                    "1 MiB blocks: three FULLY_PRESENT, one NOT_PRESENT (ROOT-B, all zeros); chunk ratio"
                    " 4,096, so no sector-bitmap entry falls between the four payload entries",
                    "the ChromiumOS disk of i01: what TitaniumOS's pull-vhdx step produces"]},
        {"id": "v04-vhdx-zst", "file": "vdisk/v04-dynamic.vhdx.zst", "kind": "zstd", "of": "v03-dynamic-vhdx",
         "covers": ["v03 compressed with Zstandard as TitaniumOS archives it (.vhdx.zst): RLE blocks for runs"
                    " of one byte, raw blocks otherwise, content size and checksum; starts with 'vhdxfile'"
                    " once decompressed"]},
        {"id": "v05-qcow2", "file": "vdisk/v05-qcow2.qcow2", "kind": "qcow2", "disk": "i02-mbr-logical",
         "covers": ["qcow2 version 3, 64 KiB clusters: header with a feature-name table extension, L1 and L2"
                    " tables, refcount table and block", "a deflate-compressed cluster (raw deflate, 4 KiB"
                    " window as qemu requires), an all-zero cluster marked with the v3 zero flag,"
                    " unallocated clusters, normal clusters"]},
    ],
    "verity": [
        {"id": "r01-dm-verity", "file": "fs/r01-ext4-stateful.verity", "of": "e02-ext4-stateful",
         "salt": "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90",
         "uuid": "11111111-2222-4333-8444-555555555555",
         "covers": ["a dm-verity hash device for e02 as `veritysetup format` writes it: 512-byte version 1"
                    " superblock (padded to 4 KiB), then a two-level SHA-256 hash tree (top level first),"
                    " salt prepended to every hashed block; the manifest gives the root hash. ChromiumOS"
                    " verifies ROOT-A this way"]},
    ],
}


def main() -> None:
    path = os.path.join(HERE, "spec.json")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"types": GPT_TYPES, "fat_fragmented": FAT_FRAGMENTED, "deleted_name": "DELETED.TXT",
                   "part_guid_pattern": part_guid(0)[:-12], **SPEC}, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
