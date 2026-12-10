# Filesystems, partitioned disks and virtual disks: edge cases with known content

18 images covering the on-disk formats a ChromiumOS-derived OS build handles: **ext2** and
**ext4** filesystems, **squashfs** (gzip and zstd), **FAT12/16/32**, **GPT** (512-byte and 4096-byte sectors, the 12-partition
ChromiumOS layout, a corrupt primary header) and **MBR** with logical partitions, the virtual disk
formats **VHD** (fixed and dynamic), **VHDX**, **qcow2**, a **dm-verity** hash tree and
**Zstandard**-compressed images, and a hybrid **ISO 9660** installer image (Rock Ridge, Joliet,
El Torito with BIOS and EFI entries). They were chosen from what
[TitaniumOS](https://titaniumos.org) builds and ships: a ChromiumOS GPT disk with an ext2 ROOT-A
verified by dm-verity, an ext4 stateful partition and an EFI system partition, pulled from a build
VM as VHDX for Hyper-V and archived as `.vhdx.zst`.

`manifest.json` records what every image is meant to hold. For a filesystem: every path with its
type, mode, owner, times, size and SHA-256, link targets, device numbers, extended attributes and
where they are stored, inode numbers and free counts (ext), or short names, NT case flags, first
cluster and fragmentation (FAT). For a disk: every partition's number, name, type and partition
GUIDs, first and last LBA, attribute bits and content hash. For a virtual disk: which raw disk it
holds, its SHA-256 and which blocks or clusters are allocated, zero or compressed. For dm-verity:
the salt, level sizes and root hash.

The images nest: ROOT-A of `i01` holds `e01`, STATE holds `e02`, EFI-SYSTEM holds `f01`; `v03`
holds `i01`; `v01`, `v02` and `v05` hold `i02`; `v04` holds `v03`; `r01` is the hash tree of `e02`. `q01` holds the same tree as `e01`, as a
squashfs root filesystem; `o01` holds `f01` as its El Torito EFI image and `q01` as its live root
filesystem.

## Source and licence

- **Content:** synthetic, written for this corpus in `source/make_sources.py`. The trees are
  modelled on a ChromiumOS-style system (`/etc/lsb-release`, Upstart overrides, SELinux labels,
  sysctl hardening, an EFI boot tree) but every file is made up; binaries are placeholders, and the
  kernel partitions hold a line of text, not a signed vboot kernel.
- **Licence:** MIT, as the rest of this repository.

## What the files exercise

### Filesystems (`formats/fs/`)

| File | Covers |
| --- | --- |
| `e01-ext2-rootfs.img` | ext2 revision 1, 1 KiB blocks, 256-byte inodes; direct, single- and double-indirect block maps (a 275,000-byte file); a sparse file; fast and slow symlinks, a dangling link; a hard link, character and block devices, a FIFO, setuid and sticky modes; `security.selinux` labels in an xattr block shared by two inodes (refcount 2); UTF-8 and 255-byte names. Label `ROOT-A` |
| `e02-ext4-stateful.img` | ext4 with extents and `metadata_csum`: CRC32C on the superblock, group descriptor, both bitmaps, every inode, every directory block (checksum tail) and the xattr block; `flex_bg`, `huge_file`, `dir_nlink`, `extra_isize`; files with several extents; an unwritten (fallocated) extent; a 60-entry directory over three blocks; an xattr stored in the inode body; nanosecond and creation times. Label `STATE` |
| `f01-fat12-esp.img` | FAT12 (1.5-byte FAT entries), an EFI system partition tree; VFAT long names with checksums, including non-ASCII; an 8.3 name; an all-lower-case name stored with the NT case flags instead of a long name; a fragmented file; an empty file (cluster 0); a deleted entry (0xE5) whose data is still on disk; a volume label entry |
| `f02-fat16.img` | FAT16 at the smallest size that is FAT16 by the cluster-count rule (4,085 clusters or more); the same tree |
| `f03-fat32.img.zst` | FAT32 (65,525 clusters or more): FSInfo sector, backup boot sector and FSInfo at sectors 6-7, the root directory as a cluster chain from cluster 2; stored Zstandard-compressed (a 34,304,000-byte image in 394 KB) |
| `q01-squashfs-gzip-rootfs.sqfs` | squashfs 4.0 with gzip (zlib streams), 4 KiB blocks, the tree of `e01`: compressed inode, directory, fragment, export (NFS lookup), id and xattr tables; file tails packed into a fragment block; whole-zero blocks stored as sparse (size 0); basic and extended inodes (extended for the hard-linked file and the files with `security.selinux` labels, one xattr set shared by two inodes); devices with `new_encode_dev` numbers, a FIFO, short and long symlinks, a 255-byte name; inodes numbered children first and root last, as mksquashfs does |
| `q02-squashfs-zstd-nofrag.sqfs` | squashfs with zstd and 64 KiB blocks: no fragments (a file's tail is a short last block), no xattr table, uncompressed inode, fragment and id metadata (bit 15 of each metadata header); a block of one repeated byte as a one-block RLE zstd frame, other blocks stored (bit 24 of the size word); an empty directory (listing size 3), a file of exactly two blocks, an empty file |
| `r01-ext4-stateful.verity` | a dm-verity hash device for `e02` as `veritysetup format` writes it: version 1 superblock, a two-level SHA-256 tree (top level first), the salt prepended to every hashed block. The manifest gives the root hash a kernel command line would carry |

### Installer image (`formats/iso/`)

| File | Covers |
| --- | --- |
| `o01-iso9660-installer.iso` | ISO 9660 with level 1 names (8.3, upper case, `;1`) and two 8.3 collisions, L and M path tables, both-endian fields; Rock Ridge 1.10 as `genisoimage -R` writes it (SP and ER in the root, PX, TF, NM, SL with root, `.` and `..` components) with continuation areas (CE) for the root's ER and for a 135-character name, placed after their directory as mkisofs does; a Joliet tree (UCS-2, escape `%/E`) with that name cut to 64 characters and the symlinks left out; El Torito boot record, validation entry, a BIOS no-emulation default entry and an EFI section (platform 0xEF) whose image is `f01`, the catalog visible as `boot/boot.cat`; an isohybrid-style MBR (partition 1 type 0x17 over the whole image, partition 2 type 0xEF over the EFI image); a hard link (two records, one extent, nlink 2); empty files at extent 0 |

### Partitioned disks (`formats/disk/`)

| File | Covers |
| --- | --- |
| `i01-chromeos-gpt.bin` | the 12-partition ChromiumOS GPT layout: STATE p1, KERN-A/B/C, ROOT-A/B/C, OEM, two reserved, RWFW, EFI-SYSTEM p12, numbered out of disk order, with 1-sector placeholders; ChromeOS kernel attributes (priority bits 48-51, tries 52-55, successful bit 56: KERN-A priority 15 successful, KERN-B priority 0 with 15 tries); protective MBR, primary and backup GPT with their CRC32s; ROOT-B all zeros |
| `i02-mbr-logical.img` | classic MBR: a bootable FAT32-LBA primary, an extended partition (0x0F) holding two logical partitions linked by EBRs, a Linux swap-type primary; CHS fields for a 255-head, 63-sector geometry, absolute in the EBRs as fdisk writes them; the second half unpartitioned |
| `i03-gpt-4k-sectors.img` | GPT on 4096-byte logical sectors (4Kn): header at byte 4096, entries at byte 8192; names using all 36 UTF-16 code units and a surrogate pair |
| `i04-gpt-primary-corrupt.img` | the primary header's CRC32 no longer matches (one byte of its disk GUID changed afterwards); the backup header and entries are intact, so a reader must fall back to them as the UEFI specification requires |

### Virtual disks (`formats/vdisk/`)

| File | Covers |
| --- | --- |
| `v01-fixed.vhd` | fixed VHD: the raw disk and a 512-byte `conectix` footer (big-endian, one's-complement checksum, CHS geometry from the specification's algorithm) |
| `v02-dynamic.vhd` | dynamic VHD: footer copy at 0, `cxsparse` header, a BAT with `0xFFFFFFFF` for the unallocated second block, a 2 MiB block with its sector bitmap |
| `v03-dynamic.vhdx` | VHDX: `vhdxfile` identifier, two headers and two region tables with CRC32C, an empty 1 MiB log, metadata (file parameters, virtual size, 512-byte logical and 4096-byte physical sectors, page 83 data), a BAT with three FULLY_PRESENT blocks and one NOT_PRESENT (the zero ROOT-B); chunk ratio 4,096 |
| `v04-dynamic.vhdx.zst` | `v03` compressed with Zstandard (RLE and raw blocks, content size, checksum) |
| `v05-qcow2.qcow2` | qcow2 version 3, 64 KiB clusters: a feature-name table extension, L1 and L2 tables, refcount table and block; normal, unallocated and zero-flag clusters, and a deflate-compressed cluster (raw deflate, 4 KiB window, as qemu requires) |

**Not covered yet:** btrfs, XFS, erofs, F2FS, NTFS, exFAT, UDF; ISO 9660 level 2/3 names, files over 4 GiB (multi-extent), Rock Ridge deep-directory relocation (RE, CL, PL), RRIP 1.12 inode numbers, zisofs, multisession, a GPT in the ISO system area; squashfs with xz, lzo or lz4, compressor options, directory indexes (directories over 8 KiB) or out-of-line xattr values; LVM, LUKS and
dm-crypt; VMDK, VDI and qcow2 backing files or snapshots; a VHDX with a log to replay or a
differencing parent; ext4 extent trees deeper than the inode, htree-indexed directories, inline
data and journals with transactions; a signed vboot kernel partition; Android sparse images.
Additions are welcome: append a case to `source/make_sources.py`.

## Formats

| Path in `formats/` | Format | How it was produced | Independent of the tool under test |
| --- | --- | --- | --- |
| `fs/e0*` | ext2, ext4 | `build_corpus.py`, from the ext4 disk layout documentation (kernel.org) | **spec-built** (not mke2fs) |
| `fs/f0*` | FAT12/16/32 | `build_corpus.py`, from Microsoft's FAT specification | **spec-built** (not mkfs.fat) |
| `fs/q0*` | squashfs 4.0 | `build_corpus.py`, from the kernel's `Documentation/filesystems/squashfs.rst` and the squashfs-tools on-disk layout; zlib streams use this script's deflate, zstd frames hold only RLE blocks | **spec-built** (not mksquashfs) |
| `fs/r01*` | dm-verity | `build_corpus.py`, from the kernel's dm-verity documentation and the veritysetup on-disk format | **spec-built** |
| `iso/` | ISO 9660, Rock Ridge, Joliet, El Torito | `build_corpus.py`, from ECMA-119 4th edition, SUSP 1.10 / RRIP 1.10 (IEEE P1281/P1282 drafts), the Joliet specification and the El Torito 1.0 specification | **spec-built** (not genisoimage or xorriso) |
| `disk/` | GPT, MBR | `build_corpus.py`, from UEFI 2.10 chapter 5 and the ChromiumOS disk format | **spec-built** |
| `vdisk/*.vhd` | VHD | `build_corpus.py`, from the Virtual Hard Disk Image Format Specification | **spec-built** |
| `vdisk/*.vhdx*` | VHDX | `build_corpus.py`, from [MS-VHDX] | **spec-built** |
| `vdisk/*.qcow2` | qcow2 v3 | `build_corpus.py`, from qemu's `docs/interop/qcow2.txt` | **spec-built** |
| `*.zst` | Zstandard | `build_corpus.py`: raw and RLE blocks, XXH64 checksum (RFC 8878) | **spec-built** |

Spec-built images are not what mke2fs, mkfs.fat, qemu-img or Hyper-V write byte for byte (they
choose their own layouts, reserved areas and padding), so images made by those tools are worth
adding next to these, with their provenance.

## Files

- `manifest.json`: counts per kind, then one entry per image: `id`, `kind`, `file`, `covers`,
  `bytes`, `sha256` and the details above.
- `source/make_sources.py`: the trees, disks and virtual disks as Python data; writes
  `source/spec.json`. To add a case, append it there and run
  `python3 source/make_sources.py && python3 build_corpus.py && python3 verify_corpus.py`.
- `build_corpus.py`: rebuilds `formats/` and `manifest.json` from `source/spec.json` (Python 3.12+,
  standard library only; deflate is written here, so no zlib build affects the bytes). All images
  are byte-identical across Python versions.
- `verify_corpus.py`: reads every image back with its own readers, written from the specifications
  and sharing no code with the builder: ext2/ext4 (block maps, extents, directories, xattrs, every
  `metadata_csum` checksum, bitmaps against free counts, `i_blocks`), FAT (chains, long names and
  their checksums, FSInfo, backup boot sector, the deleted entry), GPT (CRC32s, backup fallback,
  overlap), squashfs (metadata blocks, every table, directory listings against inodes, fragments,
  sparse blocks, export table, link counts; `zlib` inflates gzip blocks), ISO 9660 (both-endian
  fields, path tables against the directory walk, record order, Rock Ridge with continuation areas,
  Joliet, the El Torito catalog and its checksum, the system-area MBR) and MBR/EBR chains with CHS fields, VHD, VHDX, qcow2 (refcounts against the clusters in
  use; `zlib` inflates the compressed cluster), dm-verity and Zstandard. Each virtual disk is
  expanded and compared with the raw disk it holds, and each filesystem is found again inside its
  partition. Prints `ALL OK` in about two seconds.

## How it was generated

1. Wrote the trees, disks and virtual disks as data in `source/make_sources.py`.
2. Wrote each format from its specification in `build_corpus.py`.
3. Wrote the verifier, then flipped random bits in the non-zero bytes of each image (with the file
   hash check bypassed, so only the readers could notice). This found two bugs in the first build:
   the FAT32 boot sector named cluster 2 as the root directory while the builder had put file data
   there, and the EBRs' CHS fields were relative to the EBR instead of absolute. Both are fixed.
   What is still not caught is what no reader can see: the backup-only fields of `i04`'s ignored
   primary header, three bit flips in `v05`'s deflate stream that inflate to the same 64 KiB, and
   flips in the unused padding bits at the end of `q01`'s deflate streams (2 of 300 squashfs flips).
   On `o01` the first runs missed flips in fields the reader skipped (the `..` records, Joliet
   dates, the RRIP descriptor text, unused descriptor fields); the reader now checks them, and
   2,400 flips over four seeds are all caught.
4. Cross-checked (December 2026): `e2fsck -fn` reports both ext images clean; `debugfs` shows the
   xattrs, the unwritten extent and the multi-extent files; the Linux kernel mounts both read-only
   and every file's hash matches the manifest; `blkid` reads the labels, UUIDs and FAT versions of
   all three FAT images, the GPTs of `i01` and `i04`, and the verity superblock; `file` identifies
   the VHD, VHDX, qcow2 and Zstandard files. The kernel mounts both squashfs images (`mount -t
   squashfs -o ro,loop`), and every path's type, mode, owner, mtime, link count, inode number,
   content hash, link target, device number and xattrs matches the manifest; `blkid` and `file`
   read both superblocks. For `o01` (this kernel has no iso9660 driver), libarchive 3.7 as bundled
   in CMake 3.28 (`cmake -E tar tvf`, `xf`) lists and extracts every path with its Rock Ridge name,
   mode, owner, mtime, hard link and symlink target, and every file's hash matches; `blkid -p` reads
   the volume descriptors, the El Torito boot record and the MBR; `file` calls it a bootable ISO
   9660 image with a DOS/MBR boot sector. qemu-img, Hyper-V, unsquashfs, mtools, fsck.fat, sgdisk and
   veritysetup were not available where this was built: `qemu-img check` / `qemu-img compare`
   on the virtual disks, `unsquashfs -lls` on `q01` and `q02`, `xorriso -indev o01-iso9660-installer.iso -report_el_torito plain`,
   `isoinfo -d -J -R` and booting `o01` in a UEFI VM, and `Mount-VHD` on `v03` are the most useful next checks.
5. Built with Python 3.12 and 3.13 and compared hashes: identical.

## Reader behaviour it shows

- **libarchive and Rock Ridge continuation areas:** libarchive reads an ISO front to back and
  refuses a CE area that lies before the directory that points to it ("Invalid parameter in SUSP
  "CE" extension"), though SUSP allows it anywhere. The first build put all CE areas in one sector
  ahead of the directories; `o01` now puts them after each directory, as mkisofs does.
- **`blkid` and Joliet:** when a Joliet descriptor is present, `blkid` reports its volume id
  (`TitaniumOS-USB`) as `LABEL`, not the primary `TITANIUMOS_INSTALL`; `/dev/disk/by-label` links
  follow that.

- **`blkid` and 4Kn images:** run on `i03` as a plain file, `blkid` assumes 512-byte sectors and
  reports only the protective MBR (`PTTYPE="PMBR"`). Attached as a 4Kn device
  (`losetup --sector-size 4096`), the GPT is found.
- **`file` and qcow2:** `file` (5.45) describes `v05` as "AES-encrypted" although its
  `crypt_method` field (bytes 32-35) is 0; the magic rule misreads the version 3 header.
- **`file` and ext4:** `file` reports `e02` as "ext2 filesystem data" with an `(extents)` flag; it
  names the family, not the revision.
- **CHS fields** are meaningless on disks this size, but some partitioners still check them;
  `i02` keeps them consistent with a 255/63 geometry, so a mismatch report means a reader bug.
