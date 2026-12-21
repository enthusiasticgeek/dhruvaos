#!/usr/bin/env python3
"""QEMU test: DharaFS Tier 1 boot after a clean shutdown (2026-12-21).

Until 2026-12-21 no boot was ever Tier 1: the dirindex snapshot header's
checksum covered its own field, so the snapshot never verified and every
clean shutdown still booted Tier 2 (unseen, because Tier 2 also works). This
test keeps the fast path real AND safe:

1. fresh card: write 20 files, `shutdown`
2. boot: must be Tier 1 ("scan skipped entirely"); every file reads back;
   then 10 more files (5 new, 5 overwrites) and the guest is KILLED
   (no clean shutdown: a power cut)
3. boot: must NOT be Tier 1 (the clean checkpoint is stale: the write cursor
   moved on); every file has its latest content; `shutdown`
4. boot: Tier 1 again; every file still has its latest content

Usage: python3 test/qemu_dharafs_tier1_test.py build/dhruva.elf
"""
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402  (boot/cmd helpers)

TIER1 = "scan skipped entirely (Tier 1 fast path)"


def main() -> int:
    elf = sys.argv[1]
    tmp = tempfile.mkdtemp(prefix="tier1_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    ok = True
    expect = {}

    def check(cond, label):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        ok &= bool(cond)

    def boot_text(st):
        b = st["buf"]
        return b.decode(errors="replace") if isinstance(b, bytes) else b

    def verify(cmd, label):
        bad = []
        for path, want in sorted(expect.items()):
            out = cmd(f"cat {path}", want.encode(), 20)
            if want not in out:
                bad.append(path)
        check(not bad, f"{label}: all {len(expect)} files read back" + (f" (wrong: {bad[:5]})" if bad else ""))

    def write(cmd, path, val):
        out = cmd(f"write {path} {val}", b"ok", 30)
        expect[path] = val
        return "ok" in out

    try:
        # 1. fresh card
        q, st = ev.boot(elf, sd)
        cmd = ev.make_cmd(q, st)
        try:
            check(all(write(cmd, f"/f{i}", f"one{i}x") for i in range(20)), "20 files written")
            out = cmd("shutdown", b"SAFE TO POWER OFF", 60)
            check("clean=1" in out, "shutdown wrote a clean checkpoint")
        finally:
            q.kill()
            q.wait()

        # 2. Tier 1, then a power cut after more writes
        q, st = ev.boot(elf, sd)
        cmd = ev.make_cmd(q, st)
        try:
            check(TIER1 in boot_text(st), "boot after a clean shutdown is Tier 1")
            verify(cmd, "after the Tier 1 boot")
            okw = all(write(cmd, f"/g{i}", f"two{i}y") for i in range(5))
            okw &= all(write(cmd, f"/f{i}", f"new{i}z") for i in range(5))
            check(okw, "10 more writes after the Tier 1 boot")
        finally:
            q.kill()          # power cut: no shutdown
            q.wait()

        # 3. the stale clean checkpoint must not be trusted
        q, st = ev.boot(elf, sd)
        cmd = ev.make_cmd(q, st)
        try:
            check(TIER1 not in boot_text(st), "boot after a power cut is not Tier 1 (write cursor moved on)")
            verify(cmd, "after the power cut")
            cmd("shutdown", b"SAFE TO POWER OFF", 60)
        finally:
            q.kill()
            q.wait()

        # 4. Tier 1 again
        q, st = ev.boot(elf, sd)
        cmd = ev.make_cmd(q, st)
        try:
            check(TIER1 in boot_text(st), "next clean shutdown gives Tier 1 again")
            verify(cmd, "after the second Tier 1 boot")
        finally:
            q.kill()
            q.wait()
    finally:
        if ok:
            shutil.rmtree(tmp, ignore_errors=True)
        else:
            print("card image kept in", tmp)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
