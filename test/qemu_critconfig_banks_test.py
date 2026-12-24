#!/usr/bin/env python3
"""Critical-config store, two banks (2026-12-24).

The real board filled the original table (31 entries) and every new key
failed. Bank 1 (slots 33-63, blocks 8256/8272) has the same format, its own
A/B copies, magic "CRC2" and generation; kernels from before it read bank 0
only. This checks:
  1. more than 31 keys are stored, plain and encrypted, and read back; the
     extra ones are in bank 1 on the card (magic + key names at 8256/8272);
  2. everything persists across a reboot;
  3. (with --old-elf <kernel from before the change>) the old kernel on the
     same card reads its 31 bank-0 entries, updates one, can't add one, and
     leaves bank 1 alone; back on the new kernel nothing is lost and the
     update is seen;
  4. bank 1's copy A header corrupted: copy B is used, nothing lost;
  5. both bank-1 headers corrupted: bank 1 starts fresh (its keys are gone),
     bank 0 is intact, the table is not reported unreadable and new keys are
     stored again.

Usage: python3 test/qemu_critconfig_banks_test.py build/dhruva.elf [--old-elf OLD.elf]
"""
import os
import re
import struct
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402  (boot/cmd helpers)
import devkey_provision as dp  # noqa: E402

BANK1_A, BANK1_B, BLOCK = 8256, 8272, 512
N_KEYS = 36                      # with the boot's own entries, well past 31
ENC = {5, 33, 35}                # these are stored encrypted


def key(i):
    return f"cb{i:02d}"


def val(i, tag=""):
    return f"v{i:02d}{tag}x{i * 7919 % 1000:03d}"


T0 = time.time()


def main() -> int:
    elf = sys.argv[1]
    old_elf = sys.argv[sys.argv.index("--old-elf") + 1] if "--old-elf" in sys.argv else None
    sd = os.path.join(tempfile.mkdtemp(prefix="ccbanks_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    secret = dp.save_secret(tempfile.mkdtemp(prefix="ccbdk_"), False)
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label + f"  ({time.time() - T0:.0f} s)", flush=True)
        if not cond and detail:
            print("   ", str(detail)[-400:])
        ok &= bool(cond)

    def session(kernel, body, provision=True):
        q, st = ev.boot(kernel, sd)
        cmd = ev.make_cmd(q, st)

        def qsend(c, pattern, timeout):
            o = cmd(c, b"\x00never", 1)
            t_end = time.time() + timeout
            while not re.search(pattern, o) and time.time() < t_end:
                o += cmd("", b"\x00never", 1)
            return o
        try:
            if provision:
                check(dp.provision(qsend, secret) == 0, "QEMU stand-in device key provisioned")
            body(qsend, st)
            cmd("shutdown", b"SAFE TO POWER OFF", 60)
        finally:
            q.kill()
            q.wait()

    # every command waits for its own reply (the console prints no prompt)
    SET_DONE = r"\nok\s*\n|critconfig: [^\n]*\n"
    GET_DONE = r"critconfig get \S+[\r\n]+[^\r\n]+[\r\n]"   # line ends can be \r\r\n

    def cset(q, k, v, enc=False):
        c = f"critconfig set {k} {v}" + (" --encrypted" if enc else "")
        return q(c, SET_DONE, 60).split(c)[-1]

    def get(q, i, k=None):
        k = k or key(i)
        return q(f"critconfig get {k}", GET_DONE, 20).split(f"critconfig get {k}")[-1]

    def list_count(q):
        out = q("critconfig list", r"entries in use", 30)
        m = re.search(r"critconfig: (\d+) of 62 entries in use", out)
        return (int(m.group(1)) if m else -1), out

    def read_all(cmd, tag_for=lambda i: ""):
        bad = [i for i in range(1, N_KEYS + 1) if val(i, tag_for(i)) not in get(cmd, i)]
        return bad

    # 1. fill past 31
    def fill(cmd, st):
        fails = []
        for i in range(1, N_KEYS + 1):
            out = cset(cmd, key(i), val(i), i in ENC)
            if not re.search(r"\nok\s*\n", "\n" + out.lstrip("\r\n")):
                fails.append((i, out[-160:]))
        check(not fails, f"{N_KEYS} keys stored (3 encrypted), none refused", fails[:2])
        n, out = list_count(cmd)
        check(n > 31, f"critconfig list: {n} of 62 entries in use (more than bank 0's 31)", out)
        bad = read_all(cmd)
        check(not bad, "every key reads back its value, plain and encrypted", bad)
    session(elf, fill)

    with open(sd, "rb") as f:
        img = f.read()
    for name, base in (("A", BANK1_A), ("B", BANK1_B)):
        hdr = img[base * BLOCK: base * BLOCK + 12]
        region = img[base * BLOCK: (base + 16) * BLOCK]
        names = [key(i) for i in range(1, N_KEYS + 1) if key(i).encode() in region]
        check(hdr[:4] == b"CRC2" and names, f"bank 1 copy {name} on the card: magic CRC2, holds {names}")

    # 2. reboot
    def after_reboot(cmd, st):
        bad = read_all(cmd)
        check(not bad, "after a reboot: all keys, both banks, plain and encrypted", bad)
        check("table unreadable" not in st["buf"].decode(errors="replace"), "no table read failure at boot")
    session(elf, after_reboot)

    # 3. an old kernel on the same card
    updated = {}
    if old_elf:
        def old(cmd, st):
            out = cmd("critconfig list", r"\x00never", 5)   # the old kernel prints no summary line: collect 5 s
            n = len([l for l in out.splitlines() if l.startswith("  ") and "bytes)" in l])
            check(n == 31, f"old kernel: lists its 31 bank-0 entries ({n})", out[-300:])
            # update a bank-0 key that exists (cb01 is bank 0)
            cset(cmd, key(1), val(1, "old"))
            check(val(1, "old") in get(cmd, 1), "old kernel: updates a bank-0 key")
            out = cset(cmd, "cbnew", "zzz")
            check("table full" in out, "old kernel: cannot add a key (its 31 are full)", out[-200:])
            updated[1] = "old"
        before = open(sd, "rb").read()[BANK1_A * BLOCK:(BANK1_B + 16) * BLOCK]
        session(old_elf, old)
        after = open(sd, "rb").read()[BANK1_A * BLOCK:(BANK1_B + 16) * BLOCK]
        check(before == after, "old kernel left bank 1 (blocks 8256-8287) untouched")

        def back(cmd, st):
            bad = read_all(cmd, lambda i: updated.get(i, ""))
            check(not bad, "new kernel again: nothing lost, the old kernel's update seen", bad)
        session(elf, back)
    else:
        print("[INFO] no --old-elf: rollback to a kernel from before the change not checked")

    # 4. bank 1 copy A header corrupted
    with open(sd, "r+b") as f:
        f.seek(BANK1_A * BLOCK + 4)
        f.write(struct.pack(">I", 0xDEADBEEF))   # generation changed -> header CRC fails

    def copy_b(cmd, st):
        bad = read_all(cmd, lambda i: updated.get(i, ""))
        check(not bad, "bank 1 copy A corrupt: copy B used, nothing lost", bad)
    session(elf, copy_b)

    # 5. both bank-1 headers corrupted
    with open(sd, "r+b") as f:
        for base in (BANK1_A, BANK1_B):
            f.seek(base * BLOCK)
            f.write(b"JUNK")

    def fresh(cmd, st):
        boot = st["buf"].decode(errors="replace")
        n, out = list_count(cmd)
        check(n == 31, f"both bank-1 copies corrupt: bank 1 starts fresh, bank 0's 31 remain ({n})", out[-300:])
        check(val(1, updated.get(1, "")) in get(cmd, 1), "bank-0 keys still read")
        check("table unreadable" not in boot, "not reported unreadable (writes stay possible)")
        out = cset(cmd, "cbagain", "yes")
        check("table full" not in out and "yes" in get(cmd, 0, "cbagain"),
              "a new key is stored again (in the fresh bank 1)")
    session(elf, fresh)

    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
