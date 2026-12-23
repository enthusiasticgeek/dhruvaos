# Very large files: the bulk store

DharaFS (files, streams) holds about 3.3 MB in total, so video, audio
libraries, datasets and backups go in the **bulk store** instead. The bulk
store is a partition of its own on the same card, after the boot partition.
It takes the rest of the card: about 15 GB on a 16 GB card, up to 2 TiB on
the largest SDXC cards. Its files live under `/bulk/`.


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

## Getting the partition

- A card flashed with `flash_sd_card.sh` from 2026-12-21 on already has it.
- An older card has a boot partition that covers the whole card. Put the
  card in a PC reader and run, once:

  ```text
  $ sudo tools/sd_add_bulk_partition.sh /dev/sdX
  ```

  The script copies the boot files off, shrinks the boot partition to
  256 MB, adds the bulk partition and copies the files back, checking every
  file. It never touches the kernel slots, DharaFS or the keys (the blocks
  before the boot partition).

Then, on the board, format the store once (as root). Formatting takes
milliseconds whatever the size, because nothing is erased:

```text
$ bulk info
bulk: partition at block 69632, 454656 blocks (222 MB)
bulk: not formatted -- run `bulk format`
$ bulk format
bulk: formatted: 7103 units, 218 MB
ok
```

(Output from the QEMU test's 256 MB card image; a real card shows its own
size.)

## Copying files in and out

Use scp, as in [SSH and SCP](02_ssh_scp.md), with a path under `/bulk/`:

```text
pc$ scp -O holiday.mp4 root@192.168.1.214:/bulk/holiday.mp4
pc$ scp -O root@192.168.1.214:/bulk/holiday.mp4 copy.mp4
```

Names are 1 to 25 characters over scp (31 from the shell), with no `/`.
There are no subdirectories.

## Looking after the files

```text
$ bulk fill s.bin 300123 1
bulk: wrote 300123 bytes (committed)
ok
$ bulk ls
  big.bin  100000  c119176217fc84516412953087e54ff731968833aa4a7d097c7775a0b2a4b76f  units 1 extents 1 uid 0
  s.bin  300123  8e9d342585f96da17e32ca4e9084226101f1d1664b38e9aaa8d7909c38d55f45  units 5 extents 1 uid 0
bulk: 2 files, 218 MB free
$ bulk verify s.bin
bulk: s.bin 300123 of 300123 bytes, CRC ok, SHA-256 ok
$ bulk rm big.bin
ok
$ bulk info
bulk: partition at block 69632, 454656 blocks (222 MB)
bulk: 10 of 7103 units in use (32256 bytes each), 1 files, 218 MB free
bulk: units written 14, batches read 38, CRC/header errors 0
```

(QEMU. `bulk fill` writes a test pattern and exists only in test builds;
real files come in over scp.)

- `bulk ls` shows each file's size and **SHA-256**. Compare it with
  `sha256sum` on the PC to know the copy is exact.
- `bulk verify` reads the whole file. It checks the CRC of every 512-byte
  block and the SHA-256. A damaged block is reported as `DAMAGED`. A read
  never hands back wrong data.
- `bulk info` shows how much space is used and how many read errors have
  been seen.

## What to expect

- **Power cuts:** a file being written when the power goes does not exist
  after the reboot. Its space is free again, and every other file is
  intact. A file is *replaced* only when the new copy is completely in.
- **Write once:** a bulk file is written start to end and replaced whole.
  There is no appending or editing in place. Use DharaFS for small files
  that change.
- **Speed:** a 20 MB file writes at about 0.5 MB/s in QEMU. On the board
  the limit is the network. Over WiFi a Pi 1 B measured about 400 KB/s
  into the board and 530 KB/s out of it (a 30 MB file: 75 s up, 57 s
  down), so a 1 GB file takes about 35 to 45 minutes.
- **Limits:** 128 files. Files up to the size of the partition. Not
  encrypted (see the [FAQ](../faq.md)).

The design, the on-disk format and why power loss is safe:
[docs/BULK_STORE.md](https://github.com/enthusiasticgeek/dhruvaos/blob/main/docs/BULK_STORE.md).

Next: [GPIO](04_gpio.md).
