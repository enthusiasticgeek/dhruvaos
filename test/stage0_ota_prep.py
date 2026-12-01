#!/usr/bin/env python3
"""One-time SD card preparation for stage0 updates over WiFi (`stage0 net`).

Run once with the card in the PC (sudo for a real device), or on a disk
image for tests:

    sudo python3 test/stage0_ota_prep.py /dev/sdX build/stage0.img
    python3 test/stage0_ota_prep.py sd.img build/stage0.img

On the FAT32 boot partition it:
  1. writes STAGE0A.IMG and STAGE0B.IMG, both the given stage0 zero-padded to
     a fixed capacity (64 KiB), and checks each is contiguous on disk;
  2. rewrites config.txt to boot STAGE0A.IMG, padded to exactly 512 bytes
     (one sector), so the board can switch A<->B by changing ONE letter in
     ONE sector without ever touching the FAT;
  3. writes the geometry table to raw block 9840 (STAGE0OTA in
     kernel/kernel_main.vani): data LBAs of both files, the config.txt
     sector LBA and the byte offset of the A/B letter.

The old kernel.img is left in place. Recovery if an over-the-air stage0 ever
fails to boot: put the card in a PC and edit config.txt back to the other
STAGE0x.IMG (or to kernel.img).
"""
import argparse
import os
import struct
import subprocess
import sys
import tempfile
import zlib

CAP = 65536
TABLE_BLOCK = 9840
MAGIC = 0x54305344      # "DS0T"
PAD_TAG = b"#DHRUVA-PAD"
MARKER = b"A/B kernel-slot loader"


def rd(f, lba, n=1):
    f.seek(lba * 512)
    return f.read(512 * n)


def partition_start(f):
    mbr = rd(f, 0)
    if mbr[510:512] != b"\x55\xaa":
        sys.exit("no MBR signature on the target")
    for i in range(4):
        e = mbr[446 + 16 * i: 462 + 16 * i]
        if e[4] in (0x0B, 0x0C):
            return struct.unpack_from("<I", e, 8)[0]
    sys.exit("no FAT32 partition in the MBR")


class Fat32:
    def __init__(self, f, part):
        self.f, self.part = f, part
        b = rd(f, part)
        bps, self.spc, rsvd, nfats = struct.unpack_from("<HBHB", b, 11)
        if bps != 512:
            sys.exit(f"unsupported sector size {bps}")
        self.fatsz = struct.unpack_from("<I", b, 36)[0]
        self.root = struct.unpack_from("<I", b, 44)[0]
        self.fat_lba = part + rsvd
        self.data_lba = part + rsvd + nfats * self.fatsz

    def next_cluster(self, c):
        sec, off = divmod(c * 4, 512)
        return struct.unpack_from("<I", rd(self.f, self.fat_lba + sec), off)[0] & 0x0FFFFFFF

    def chain(self, c):
        out = []
        while 2 <= c < 0x0FFFFFF8 and len(out) < 1 << 20:
            out.append(c)
            c = self.next_cluster(c)
        return out

    def lba(self, c):
        return self.data_lba + (c - 2) * self.spc

    def find(self, short11):
        for c in self.chain(self.root):
            data = rd(self.f, self.lba(c), self.spc)
            for i in range(0, len(data), 32):
                e = data[i:i + 32]
                if e[0] == 0:
                    return None
                if e[0] == 0xE5 or e[11] == 0x0F:
                    continue
                if e[:11].upper() == short11:
                    first = (struct.unpack_from("<H", e, 20)[0] << 16) | struct.unpack_from("<H", e, 26)[0]
                    return first, struct.unpack_from("<I", e, 28)[0]
        return None


def mtools(*args, target, part):
    env = dict(os.environ, MTOOLS_SKIP_CHECK="1")
    r = subprocess.run([args[0], "-i", f"{target}@@{part * 512}", *args[1:]], env=env,
                       capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"{args[0]} failed: {r.stderr.strip()}")
    return r.stdout


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", help="SD card device (/dev/sdX) or disk image")
    ap.add_argument("stage0", help="stage0 binary (build/stage0.img)")
    a = ap.parse_args()

    s0 = open(a.stage0, "rb").read()
    if MARKER not in s0:
        sys.exit(f"{a.stage0} does not look like a stage0 image (marker missing)")
    if len(s0) > CAP:
        sys.exit(f"stage0 is {len(s0)} bytes, over the {CAP}-byte capacity")

    with open(a.target, "rb") as f:
        part = partition_start(f)

    tmp = tempfile.mkdtemp(prefix="s0prep_")
    padded = os.path.join(tmp, "s0.img")
    open(padded, "wb").write(s0 + b"\0" * (CAP - len(s0)))

    # config.txt: kernel= -> STAGE0A.IMG, padded to exactly one sector
    cur = os.path.join(tmp, "config.cur")
    mtools("mcopy", "-o", "::/config.txt", cur, target=a.target, part=part)
    lines = [l for l in open(cur, "rb").read().split(b"\n")
             if l.strip() and not (l.startswith(b"#") and set(l) <= set(PAD_TAG + b"#"))
             and not l.lower().startswith(b"kernel=")]
    # 2026-11-30: HDMI on even if no monitor is detected at power-on (the
    # firmware otherwise falls back to composite and the DhruvaOS desktop,
    # `ui display desktop`, would have no HDMI signal)
    if not any(l.strip().lower().startswith(b"hdmi_force_hotplug") for l in lines):
        lines.append(b"hdmi_force_hotplug=1")
    body = b"kernel=STAGE0A.IMG\n" + b"\n".join(lines) + b"\n"
    if len(body) > 480:
        sys.exit(f"config.txt content is {len(body)} bytes; it must fit one 512-byte sector with padding")
    pad = 512 - len(body)
    padding = b""
    while pad > 0:
        n = min(pad, 64)
        padding += ((PAD_TAG + b"#" * 64)[:n - 1] + b"\n") if n >= 2 else b"\n"
        pad -= n
    cfg = body + padding
    assert len(cfg) == 512, len(cfg)
    newcfg = os.path.join(tmp, "config.txt")
    open(newcfg, "wb").write(cfg)

    mtools("mcopy", "-o", padded, "::/STAGE0A.IMG", target=a.target, part=part)
    mtools("mcopy", "-o", padded, "::/STAGE0B.IMG", target=a.target, part=part)
    mtools("mcopy", "-o", newcfg, "::/config.txt", target=a.target, part=part)
    subprocess.run(["sync"])

    with open(a.target, "rb") as f:
        fat = Fat32(f, part)
        geo = {}
        for name, short, size in (("A", b"STAGE0A IMG", CAP), ("B", b"STAGE0B IMG", CAP), ("cfg", b"CONFIG  TXT", 512)):
            hit = fat.find(short)
            if not hit:
                sys.exit(f"could not find {short!r} in the root directory after writing it")
            first, fsize = hit
            if fsize != size:
                sys.exit(f"{short!r} has size {fsize}, expected {size}")
            ch = fat.chain(first)
            need = -(-size // (fat.spc * 512))
            if len(ch) < need or any(ch[i + 1] != ch[i] + 1 for i in range(need - 1)):
                sys.exit(f"{short!r} is fragmented on disk -- free space is fragmented; re-format or defragment the boot partition")
            geo[name] = fat.lba(first)
        sector = rd(f, geo["cfg"])
        k = sector.find(b"kernel=STAGE0")
        if k < 0 or sector[k + 13:k + 14] != b"A":
            sys.exit("config.txt sector on disk does not contain kernel=STAGE0A as written")
        cfg_off = k + 13
        for name in ("A", "B"):
            if rd(f, geo[name], CAP // 512) != open(padded, "rb").read():
                sys.exit(f"STAGE0{name}.IMG readback through its computed LBA does not match")

    table = bytearray(512)
    struct.pack_into("<IIIIIIIII", table, 0, MAGIC, 1, 0, CAP, geo["A"], geo["B"], geo["cfg"], cfg_off, 0)
    struct.pack_into("<I", table, 36, len(s0))
    import hashlib
    table[40:72] = hashlib.sha256(s0).digest()
    struct.pack_into("<I", table, 72, zlib.crc32(bytes(table[:72])) & 0xFFFFFFFF)
    with open(a.target, "r+b") as f:
        f.seek(TABLE_BLOCK * 512)
        f.write(bytes(table))
        f.flush()
        os.fsync(f.fileno())
    subprocess.run(["sync"])
    print(f"prepared: STAGE0A.IMG @ LBA {geo['A']}, STAGE0B.IMG @ LBA {geo['B']}, "
          f"config.txt @ LBA {geo['cfg']} (letter at byte {cfg_off}); table at block {TABLE_BLOCK}")
    print("config.txt now boots STAGE0A.IMG; kernel.img is kept as a manual fallback")
    return 0


if __name__ == "__main__":
    sys.exit(main())
