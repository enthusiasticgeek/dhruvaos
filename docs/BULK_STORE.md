# Bulk store: files from megabytes to hundreds of gigabytes (2026-12-21)

DharaFS keeps everything in a log region of 7,599 blocks (about 3.3 MB of
data) on every card, and a file there is at most 20 KB (16 MB as a stream).
The bulk store holds the large files: video, datasets, backups, disk images.
It lives in its own partition on the same card and is reached as
`/bulk/<name>`:

    scp -O big.mp4 user@board:/bulk/big.mp4      # any size the partition holds
    scp -O user@board:/bulk/big.mp4 .
    bulk ls          # name, size, SHA-256
    bulk verify big.mp4
    bulk rm big.mp4

## Who formats it -- and is it ext4, NTFS or FAT32?

**None of those. The bulk store has its own format, made by DhruvaOS, and
the board formats it -- you never run `mkfs` or a PC format tool on it.**

| Step | Who | How |
|---|---|---|
| Create the partition | you, once, on the PC | `flash_sd_card.sh` does it while flashing (MBR type `0xDA`, "non-file-system data", the rest of the card after the 256 MB boot partition). A card flashed before 2026-12-21: `sudo tools/sd_add_bulk_partition.sh /dev/sdX` once. |
| Format it | the board, once | `bulk format` (milliseconds, any size) |
| Put files in / get them out | you | `scp -O file root@board:/bulk/file` and back; `bulk ls`, `bulk rm` |

- **It is not DharaFS either.** DharaFS (the crash-safe log for small files)
  only holds the bulk store's *catalog*; the large data sits in the `0xDA`
  partition in DhruvaOS's bulk format (superblock `DBKS`, 32 KB write-once
  units with a CRC per block).
- **Do not format it on a PC.** Windows and macOS do not recognise a `0xDA`
  partition and may offer to "format the disk" when the card is inserted:
  **cancel**. Formatting it as FAT32/exFAT/NTFS/ext4 writes a foreign file
  system there; the board then reports `bulk: not formatted` and `bulk
  format` replaces it again (anything stored is lost either way).
- **A PC cannot open it.** Move files with `scp` through the board.
- **The FAT32 partition on the card is the boot partition** (firmware and
  boot files), written by `flash_sd_card.sh`. It is not the bulk store and
  not for your data.

Why its own format instead of FAT32 or ext4: FAT32 updates its allocation
table in place (a power cut can corrupt it) and stops at 4 GB per file;
ext4 and NTFS need large drivers, journals and `fsck`. The bulk store keeps
DhruvaOS's guarantees -- a power cut leaves the old or the new file, never
a damaged one; no repair step at boot; every read checked by CRC; each call
does a bounded amount of work, so it never makes a real-time task late.

## Where it lives

The card's partition table (MBR, block 0) gets a second partition of type
`0xDA` ("non-file-system data") after the FAT32 boot partition.
`flash_sd_card.sh` creates it: the boot partition is 256 MB and the bulk
partition takes the rest of the card. On a card flashed earlier, where the
boot partition covers the whole card, `tools/sd_add_bulk_partition.sh`
adds it from a PC. It copies the boot files off, shrinks the boot
partition and copies them back. Blocks before 36864 (DharaFS, the kernel
slots, stage0's table) are never touched.

The kernel finds the partition at first use. Boot reads nothing. Exactly
one `0xDA` entry must exist. It must start at or after the end of the raw
area (`SDL_FIRST_PARTITION_BASE`), must not overlap any other partition,
and its last block must be readable (a partition larger than the card
fails here, not on the first write past the end).

## On-disk format (inside the partition, 512-byte blocks)

    blocks 0, 1     superblock, two identical copies
    unit u >= 1     blocks [64u, 64u + 64): header block + 63 data blocks

* **Superblock:** magic `DBKS`, version, 64 blocks per unit, unit count,
  the partition's start and size (a changed partition table refuses to
  mount), a random 64-bit store id, CRC32. `bulk format` writes it; it
  takes milliseconds whatever the size (no data is erased).
* **Unit (32 KB, 32,256 data bytes):** written once, never rewritten. The
  header block is written after the unit's data: magic `DBKU`, store id,
  file id, the unit's index within the file, the number of valid data
  blocks, a CRC32 for every data block, and a CRC32 of the header. A read
  checks the header (magic, store id, file id, index) and the CRC of every
  block it returns. A misdirected read (index damage, a unit reused after
  a delete) or a corrupted block is an error, never wrong data.

## The catalog (in DharaFS)

The list of files is 16 DharaFS files `/.bulk/c0` .. `/.bulk/c15`, 8 entries
each (128 bulk files). Each is root-owned, mode 0600, about 3 KB, with a
header (magic `DBKC`, store id, index, generation) and a CRC32. An entry
holds:
* the name (up to 31 characters)
* owner uid/gid and mode
* a random file id
* the length (64-bit)
* the file's SHA-256
* up to 32 extents (first unit, unit count)

DharaFS writes a file atomically, so **committing a bulk file is one
catalog-file write.** A power cut leaves either the old catalog file or
the new one.

Permissions are DharaFS's rules (`dharafs_check_permission`) applied to the
entry's owner and mode:
* reading needs read permission;
* replacing or deleting needs write permission;
* anyone may create.

A catalog file whose store id does not match the superblock (left over
from before a `bulk format`) is treated as empty.

## Writing and power loss

`bulk_open_write(name, size)` takes the final size up front (scp sends it
before the data), so the whole file's space is reserved at open:
* exactly `ceil(size / 32256)` units, in as few extents as possible;
* best fit when one free run is big enough, otherwise the largest runs
  first, up to 32 extents;
* "no space" or "too fragmented" before any byte moves.

Data goes into reserved units that no committed file references. The new
catalog entry is written only after the last unit's header. So:

| power lost during                         | after reboot |
|-------------------------------------------|--------------|
| data writes of a new file                 | the file does not exist; its space is free |
| data writes of a replacement              | the old version, intact |
| the catalog write                         | old or new version (DharaFS atomic write) |

Free space is not stored anywhere. It is computed when the store is
mounted, as every unit minus the committed files' extents. A crash cannot
leak space, and there is no fsck. A replaced or deleted file's units
become free in RAM immediately after the commit.

## Bounds (RTOS)

* `bulk_write`/`bulk_read` move at most one batch per call: 16 data blocks
  (8 KB) plus one header block. The caller holds the DharaFS mutex for one
  call and releases it between calls (as with streams), so DharaFS users
  wait at most one batch.
* Mount is bounded: one MBR read, two superblock reads, one probe read and
  16 catalog reads. It happens on first use, never at boot.
* Memory: about 100 KB from the FS arena, taken at the first mount: the
  catalog cache (128 x 368 B), the sorted used-extent table (4,160 x 8 B)
  and two handles (an 8 KB batch buffer and a 512 B header each). Nothing
  scales with the partition size.
* CPU: CRC32 and SHA-256 over every byte written or read (about 3 ms CRC
  plus SHA per 32 KB unit on the Pi 1).

## Limits

* Partition size: the MBR limit, 2 TiB.
* File size: the partition size (the length is 64-bit). `scp` accepts sizes
  up to 999,999,999,999 bytes.
* Files: 128, up to 32 extents each.
* A file is written once, start to end, and replaced whole. Appending to
  or rewriting part of an existing bulk file is not supported. That way a
  committed unit is never rewritten, and a torn write can never damage
  committed data. Use DharaFS (or a stream) for files that change in place.
* No resume: an upload interrupted by a power cut starts over.
* Data is stored in the clear, with CRC32 integrity checks and a SHA-256
  of the whole file (shown by `bulk ls`, checked by `bulk verify`). It is
  not encrypted and not authenticated. Deleted data stays on the card
  until overwritten (no TRIM/erase yet).
