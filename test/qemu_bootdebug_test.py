#!/usr/bin/env python3
"""QEMU test: the boot-debug self-tests all pass (2026-12-12).

The ~90 early-boot self-tests (DharaFS, NAND discipline, network stack,
crypto, WiFi frames, ...) only run with boot debug on. From 12-05 to
12-12 the switch could not be turned on at all (its config file was read
before the background DharaFS recovery finished), and 12 of the tests
rotted unseen. This test keeps them honest:

1. `bootdebug on` (stored in the critical config store), shutdown
2. reboot on the same card: boot debug is on, so the self-tests run
3. at least MIN_PASS "(PASS)" lines, and no line containing "(FAIL)"
4. `bootdebug off` is accepted

Usage: python3 test/qemu_bootdebug_test.py build/dhruva.elf
"""
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402  (boot/cmd helpers)

MIN_PASS = 80


def main() -> int:
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="bootdbg_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    ok = True

    def check(cond, label):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        ok &= bool(cond)

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    try:
        out = cmd("bootdebug on", b"next boots", 30)
        check("boot self-tests ON" in out, "bootdebug on stored")
        cmd("shutdown", b"SAFE TO POWER OFF", 60)
    finally:
        q.kill()
        q.wait()

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    try:
        b = st["buf"]
        b = b.decode(errors="replace") if isinstance(b, bytes) else b
        passes = b.count("(PASS)")
        fails = [ln.strip() for ln in b.splitlines() if "(FAIL)" in ln]
        check(passes >= MIN_PASS, f"boot self-tests ran ({passes} PASS lines, need >= {MIN_PASS})")
        check(not fails, "no boot self-test failed" + ("" if not fails else ": " + " | ".join(f[:120] for f in fails[:5])))
        out = cmd("bootdebug off", b"self-tests off", 30)
        check("boot self-tests off" in out, "bootdebug off")
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
