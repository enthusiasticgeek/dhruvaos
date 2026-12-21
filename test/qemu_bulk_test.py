#!/usr/bin/env python3
"""QEMU test: the bulk store (kernel/fs/bulk.vani, docs/BULK_STORE.md).

The card image (256 MB, sparse) gets the layout flash_sd_card.sh writes:
a FAT partition at block 36864 and a type-0xDA bulk partition after it.

  1. a card with no bulk partition: `bulk info` says so (separate image)
  2. `bulk info` before formatting, then `bulk format`
  3. a 20 MB file (beyond DharaFS's 16 MB stream limit) written with
     `bulk fill`: `bulk ls` shows its size and the SHA-256 the host
     computes; `bulk verify` reads it back (CRC per block, SHA-256, pattern)
  4. replacing it with a 100 KB version: the old units are free again
  5. a QEMU kill in the middle of a second 20 MB write: after the reboot
     the store holds exactly the committed files, the space is free
  6. a flipped byte in a data block on the card: `bulk verify` reports
     the damage (never returns wrong data); `bulk rm` removes the file
  7. scp -O up into /bulk/ and back, byte-exact (300 KB: 10 units, a
     partial unit and a partial block)
  8. the catalog survives a reboot; units in use == the files' units

Usage: python3 test/qemu_bulk_test.py build/dhruva.elf
"""
import base64
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402
import qemu_dharafs_index_eviction_test as ev  # noqa: E402

PORT = 22232
IMG_MB = 256
P1_START, P1_BLOCKS = 36864, 32768
P2_START = P1_START + P1_BLOCKS
UNIT_BLOCKS, UDATA = 64, 32256


def make_card(path, with_bulk=True):
    with open(path, "wb") as f:
        f.truncate(IMG_MB * 1024 * 1024)
        mbr = bytearray(512)
        total = IMG_MB * 2048
        ents = [(0x0C, P1_START, P1_BLOCKS)]
        if with_bulk:
            ents.append((0xDA, P2_START, total - P2_START))
        for i, (t, s, n) in enumerate(ents):
            o = 446 + 16 * i
            mbr[o + 4] = t
            mbr[o + 8:o + 16] = struct.pack("<II", s, n)
        mbr[510:512] = b"\x55\xaa"
        f.seek(0)
        f.write(mbr)


def pattern(n, seed):
    try:
        import numpy as np
        i = np.arange(n, dtype=np.uint64)
        return (((i * 31 + seed + (i >> 12)) & 0xFFFFFFFF) & 0xFF).astype(np.uint8).tobytes()
    except ImportError:
        return bytes((((i * 31 + seed + (i >> 12)) & 0xFFFFFFFF) & 0xFF) for i in range(n))


def boot(elf, sd, net=False):
    extra = []
    if net:
        extra = ["-device", "usb-net,netdev=n0", "-netdev", f"user,id=n0,hostfwd=tcp:127.0.0.1:{PORT}-:22"]
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough"] + extra,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    buf = p4._wait_for_boot_ready(q, p4.BOOT_READY_TIMEOUT_S)
    buf = p4._wait_for_recovery_complete(q, buf, p4.BOOT_READY_TIMEOUT_S)
    st = {"buf": buf}
    return q, st, ev.make_cmd(q, st)


def units_used(out):
    m = re.search(r"bulk: (\d+) of (\d+) units in use", out)
    return int(m.group(1)) if m else None


def main():
    elf = sys.argv[1]
    tmp = tempfile.mkdtemp(prefix="bulktest_")
    try:
        return run(elf, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run(elf, tmp):
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-10:]))
        ok &= bool(cond)

    def ucount(n):
        return (n + UDATA - 1) // UDATA

    # 1. no bulk partition
    plain = os.path.join(tmp, "plain.img")
    make_card(plain, with_bulk=False)
    q, st, cmd = boot(elf, plain)
    try:
        cmd("", b"zz", 2)
        out = cmd("bulk info", b"\r\n", 20) + cmd("", b"zz", 1)
        check("no bulk partition" in out, "a card without a 0xDA partition: `bulk info` says so", out)
        out = cmd("bulk fill x 1000 1", b"bulk:", 20) + cmd("", b"zz", 1)
        check("no bulk store" in out or "no bulk partition" in out, "writes are refused without a partition", out)
    finally:
        q.kill()
        q.wait()
    os.unlink(plain)

    sd = os.path.join(tmp, "sd.img")
    make_card(sd)
    big = 20 * 1000 * 1000
    big_sha = hashlib.sha256(pattern(big, 7)).hexdigest()
    q, st, cmd = boot(elf, sd)
    try:
        cmd("", b"zz", 2)
        # 2. format
        out = cmd("bulk info", b"\r\n", 20) + cmd("", b"zz", 1)
        check("not formatted" in out and f"block {P2_START}" in out, "partition found, not formatted yet", out)
        out = cmd("bulk format", b"ok\r\n", 60)
        check("formatted" in out, "bulk format", out)
        out = cmd("bulk info", b"units in use", 20)
        total_units = (IMG_MB * 2048 - P2_START) // UNIT_BLOCKS - 1
        check(f"0 of {total_units} units in use" in out, f"empty store: 0 of {total_units} units", out)

        # 3. 20 MB
        t0 = time.time()
        out = cmd(f"bulk fill big.bin {big} 7", b"ok\r\n", 1800)
        secs = time.time() - t0
        check(f"wrote {big} bytes" in out, f"20 MB file written ({secs:.0f} s, {big / secs / 1e6:.2f} MB/s in QEMU)", out)
        out = cmd("bulk ls", b"free", 30)
        check(re.search(r"big\.bin\s+%d\s+%s" % (big, big_sha), out) is not None, "`bulk ls`: size and the host's SHA-256", out)
        out = cmd("bulk verify big.bin 7", b"bulk: big.bin", 1800) + cmd("", b"zz", 2)
        check("CRC ok" in out and "SHA-256 ok" in out and "pattern ok" in out, "`bulk verify`: every block's CRC, the SHA-256 and the pattern", out)
        out = cmd("bulk info", b"units in use", 20)
        check(units_used(out) == ucount(big), f"units in use == the file's ({units_used(out)} vs {ucount(big)})", out)

        # 4. replace
        out = cmd("bulk fill big.bin 100000 3", b"ok\r\n", 300)
        check("wrote 100000 bytes" in out, "replaced by a 100 KB version", out)
        out = cmd("bulk verify big.bin 3", b"bulk: big.bin", 300) + cmd("", b"zz", 2)
        check("SHA-256 ok" in out and "pattern ok" in out, "the new version reads back", out)
        out = cmd("bulk info", b"units in use", 20)
        check(units_used(out) == ucount(100000), f"the old version's units are free ({units_used(out)} in use)", out)

        # 5. kill mid-write
        q.stdin.write(f"bulk fill new.bin {big} 1\r".encode())
        q.stdin.flush()
        time.sleep(4.0)
    finally:
        q.kill()
        q.wait()

    q, st, cmd = boot(elf, sd)
    try:
        cmd("", b"zz", 2)
        out = cmd("bulk ls", b"free", 30)
        check("big.bin" in out and "new.bin" not in out, "after a kill mid-write: the killed file does not exist", out)
        out = cmd("bulk verify big.bin 3", b"bulk: big.bin", 300) + cmd("", b"zz", 2)
        check("SHA-256 ok" in out and "pattern ok" in out, "the committed file is intact", out)
        out = cmd("bulk info", b"units in use", 20)
        check(units_used(out) == ucount(100000), f"no space leaked by the killed write ({units_used(out)} in use)", out)
        out = cmd("bulk fill dmg.bin 50000 5", b"ok\r\n", 300)
        check("wrote 50000 bytes" in out, "a 50 KB file to damage", out)
        out = cmd("bulk ls", b"free", 30)
        m = re.search(r"dmg\.bin\s+50000\s+\S+\s+units (\d+)", out)
        check(m is not None, "`bulk ls` shows its first unit", out)
        first_unit = int(m.group(1)) if m else 0
    finally:
        q.kill()
        q.wait()

    # 6. flip a byte in the second data block of its first unit
    if first_unit:
        with open(sd, "r+b") as f:
            off = (P2_START + first_unit * UNIT_BLOCKS + 2) * 512 + 100
            f.seek(off)
            b = f.read(1)
            f.seek(off)
            f.write(bytes([b[0] ^ 0x40]))

    # 7. scp (with the network), 8. after a reboot
    keypath = os.path.join(tmp, "root")
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", keypath], check=True)
    pub = base64.b64decode(open(keypath + ".pub").read().split()[1])[-32:].hex()
    askpass = os.path.join(tmp, "askpass.sh")
    with open(askpass, "w") as f:
        f.write("#!/bin/sh\necho 'Rootpw12345'\n")
    os.chmod(askpass, 0o700)

    def scp(*args):
        env = dict(os.environ, SSH_ASKPASS=askpass, SSH_ASKPASS_REQUIRE="force", DISPLAY=":0")
        c = ["scp", "-O", "-P", str(PORT), "-i", keypath, "-o", "StrictHostKeyChecking=no",
             "-o", "UserKnownHostsFile=/dev/null", "-o", "IdentitiesOnly=yes", "-o", "NumberOfPasswordPrompts=1",
             "-o", "ConnectTimeout=120", *args]
        r = subprocess.run(c, capture_output=True, text=True, timeout=900, env=env, stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout + r.stderr

    q, st, cmd = boot(elf, sd, net=True)
    try:
        cmd("", b"zz", 2)
        out = cmd("bulk verify dmg.bin 5", b"bulk: dmg.bin", 120) + cmd("", b"zz", 2)
        check("DAMAGED" in out and "pattern ok" not in out, "a flipped byte on the card: `bulk verify` reports the damage", out)
        out = cmd("bulk rm dmg.bin", b"\r\n", 60) + cmd("", b"zz", 2)
        check("ok" in out, "`bulk rm` removes it", out)

        deadline = time.time() + 120
        while time.time() < deadline and "BOUND" not in cmd("ifconfig", b"dhcp", 10):
            time.sleep(2)
        cmd(f"sshkey add 0 {pub}", b"ok", 30)
        cmd("passwd root Rootpw12345", b"ok", 120)
        out = cmd("sshd start", b"sessions this boot", 20)
        check("running" in out, "sshd running", out)
        up = os.path.join(tmp, "up.bin")
        down = os.path.join(tmp, "down.bin")
        blob = os.urandom(300 * 1000 + 123)
        with open(up, "wb") as f:
            f.write(blob)
        t0 = time.time()
        rc, so = scp(up, "root@127.0.0.1:/bulk/s.bin")
        check(rc == 0, f"scp -O up into /bulk/ ({len(blob)} bytes, rc={rc}, {time.time() - t0:.0f} s)", so)
        rc, so = scp("root@127.0.0.1:/bulk/s.bin", down)
        same = os.path.exists(down) and open(down, "rb").read() == blob
        check(rc == 0 and same, f"scp -O down from /bulk/ returns the same bytes (rc={rc})", so)
        out = cmd("bulk ls", b"free", 30)
        check(hashlib.sha256(blob).hexdigest() in out, "`bulk ls` SHA-256 == the uploaded file's", out)
        rc, so = scp("root@127.0.0.1:/bulk/nonexistent", down + "2")
        check(rc != 0, "scp of a missing bulk file fails cleanly", so)
    finally:
        q.kill()
        q.wait()

    q, st, cmd = boot(elf, sd)
    try:
        cmd("", b"zz", 2)
        out = cmd("bulk ls", b"free", 30)
        check("big.bin" in out and "s.bin" in out and "dmg.bin" not in out, "the catalog survives a reboot", out)
        out = cmd("bulk info", b"units in use", 20)
        want = ucount(100000) + ucount(len(blob))
        check(units_used(out) == want, f"units in use == the files' ({units_used(out)} vs {want})", out)
        out = cmd("bulk verify s.bin", b"bulk: s.bin", 120) + cmd("", b"zz", 2)
        check("CRC ok" in out and "SHA-256 ok" in out, "the scp'd file verifies after the reboot", out)
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
