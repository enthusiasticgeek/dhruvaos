#!/usr/bin/env python3
"""QEMU test: DharaFS media encryption -- per-block key state across reboots.

Each block's crypto metadata says plaintext / legacy-key / device-key, so
all three coexist and reads follow the block, not the RAM on/off switch.

  boot 1: write A (plain); crypto on (legacy key: no device key yet) -> B;
          crypto off -> C (plain)
  boot 2: A,B,C read back (B is decrypted although the switch is OFF);
          the OFF policy persisted; crypto on -> D (legacy); provision the
          device key (QEMU RAM stand-in OTP) -> E (device key); everything
          still reads after background compaction relocates blocks
  boot 3: the QEMU stand-in OTP is gone (it lives in RAM): A..D still read,
          E must NOT (device-key blocks are bound to the key); ON persisted.

Usage: python3 test/qemu_media_crypto_test.py build/dhruva.elf
"""
import os
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402
import devkey_provision as dp  # noqa: E402

VAL = {"A": "plainAlpha1", "B": "legacyBravo2", "C": "plainCharlie3", "D": "legacyDelta4", "E": "devkeyEcho5"}


def main() -> int:
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="mcrypt_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    ok = True

    def check(cond, label):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        ok &= bool(cond)

    def session():
        q, st = ev.boot(elf, sd)
        cmd = ev.make_cmd(q, st)
        cmd("", b"zz", 5)
        return q, st, cmd

    def readback(cmd, names):
        return {n: (VAL[n] in cmd(f"cat /{n}", VAL[n].encode(), 30)) for n in names}

    q, st, cmd = session()
    try:
        cmd(f"write /A {VAL['A']}", b"ok\r\n", 60)
        out = cmd("crypto on", b"encryption: ON", 120)
        check("LEGACY" in out, "boot1: crypto on uses the legacy key (no device key yet)")
        cmd(f"write /B {VAL['B']}", b"ok\r\n", 120)
        cmd("crypto off", b"encryption: OFF", 60)
        cmd(f"write /C {VAL['C']}", b"ok\r\n", 60)
        r = readback(cmd, "ABC")
        check(all(r.values()), f"boot1: A,B,C read back {r}")
        cmd("shutdown", b"SAFE TO POWER OFF", 60)
    finally:
        q.kill(); q.wait()

    q, st, cmd = session()
    try:
        r = readback(cmd, "ABC")
        check(all(r.values()), f"boot2: A,B,C read back with the switch OFF {r}")
        out = cmd("crypto status", b"encryption:", 30)
        check("OFF" in out, "boot2: OFF policy persisted")
        cmd("crypto on", b"encryption: ON", 120)
        cmd(f"write /D {VAL['D']}", b"ok\r\n", 120)
        keydir = tempfile.mkdtemp(prefix="mcdk_")
        secret = dp.save_secret(keydir, False)

        def qsend(c, pattern, timeout):
            import re as _re
            o = cmd(c, b"\x00never", 1)
            t_end = time.time() + timeout
            while not _re.search(pattern, o) and time.time() < t_end:
                o += cmd("", b"\x00never", 1)
            return o
        check(dp.provision(qsend, secret) == 0, "boot2: device key provisioned (QEMU stand-in)")
        cmd(f"write /E {VAL['E']}", b"ok\r\n", 120)
        r = readback(cmd, "ABCDE")
        check(all(r.values()), f"boot2: A..E read back {r}")
        # let background compaction relocate (log changed) and re-check
        t_end = time.time() + 60
        while time.time() < t_end:
            if "checkpoint write" in cmd("", b"checkpoint write", 5):
                break
        r = readback(cmd, "ABCDE")
        check(all(r.values()), f"boot2: A..E still read after compaction {r}")
        cmd("shutdown", b"SAFE TO POWER OFF", 60)
    finally:
        q.kill(); q.wait()

    q, st, cmd = session()
    try:
        out = cmd("crypto status", b"encryption:", 30)
        check("ON" in out, "boot3: ON policy persisted")
        r = readback(cmd, "ABCD")
        check(all(r.values()), f"boot3: A..D (plain + legacy) read back {r}")
        out = cmd("cat /E", b"\r\n", 20) + cmd("", b"zz", 3)
        check(VAL["E"] not in out, "boot3: device-key block E unreadable without the device key")
    finally:
        q.kill(); q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
