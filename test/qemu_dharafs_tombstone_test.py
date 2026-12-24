#!/usr/bin/env python3
"""QEMU test: DharaFS tombstone retirement (2026-12-13).

A delete appends a tombstone; compaction used to carry it forever (one block
per deleted path). A tombstone may go once a COMPLETED pass has carried it
(that pass dropped and erased every older copy of the path); the checkpoint
records the last completed pass id, a crash keeps the old one.

1. 160 files, 120 deleted. `catchup` (pass 1) carries the tombstones,
   `catchup` (pass 2) retires them: `fsstat` reports them, the used blocks
   drop, deleted files stay "(not found)", kept files read back.
2. Crash cycles: overwrite + delete a second set, start `catchup` and kill
   QEMU after a varying delay (mid-pass), reboot. Every deleted file must stay
   deleted and every kept file must read its latest value -- after the
   reboot, and again after two more passes (which retire what the crashed
   pass stamped only if a later pass completes).
3. Unclean reboot after retirement: still deleted, kept files intact.

Usage: python3 test/qemu_dharafs_tombstone_test.py build/dhruva.elf
"""
import os
import re
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402

N1, D1 = 160, 120
N2, D2 = 60, 40


def main() -> int:
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="dfstomb_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    ok = True

    def check(cond, label):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        ok &= bool(cond)

    state = {}

    def start():
        q, st = ev.boot(elf, sd)
        state["q"], state["st"], state["cmd"] = q, st, ev.make_cmd(q, st)
        # 2026-12-24: wait for DharaFS's background recovery scan. Until it
        # completes, a read of a path it has not reached yet may say "not
        # found" (by design: dharafs_find_latest_block_raw); verifying before
        # it finished failed once, with the scan's completion line arriving
        # in the middle of a `cat`.
        # A boot that used the Tier 1 checkpoint runs no scan (and prints no
        # marker); one that says "Tier 1 not used" or "recovery is running in
        # the background" does.
        marker = b"background recovery scan complete"
        scanning = (b"Tier 1 not used" in st["buf"]) or (b"recovery is running in the background" in st["buf"])
        if scanning and marker not in st["buf"]:
            state["cmd"]("", marker, 180)
        return state["cmd"]

    def stop(clean=False):
        q = state["q"]
        if clean:
            state["cmd"]("shutdown", b"SAFE TO POWER OFF", 60)
        q.kill()
        q.wait()

    def fsstat(cmd):
        out = cmd("fsstat", b"writes refused for space", 60)
        m = re.search(r"(\d+) of (\d+) blocks used.*?tombstones retired (\d+)", out, re.S)
        return out, (int(m.group(1)), int(m.group(3))) if m else None

    def verify(cmd, expect, label):
        bad = []
        for path, val in expect.items():
            want = (val if val is not None else "(not found)").encode()
            out = cmd(f"cat {path}", want, 10)
            if val is None:
                if "(not found)" not in out:
                    bad.append((path, "resurrected", out.strip()[-40:]))
            elif val not in out:
                bad.append((path, "wrong", out.strip()[-40:]))
        check(not bad, f"{label}: {len(expect)} paths as expected" + ("" if not bad else f" -- {bad[:3]}"))

    expect = {}
    cmd = start()
    try:
        for i in range(N1):
            cmd(f"write /t{i} v{i}x", b"ok", 30)
            expect[f"/t{i}"] = f"v{i}x"
        for i in range(D1):
            cmd(f"rm /t{i}", b"ok", 30)
            expect[f"/t{i}"] = None
        _, s0 = fsstat(cmd)
        # passes (a background one may already have done part of the work):
        # the first carries the tombstones, the next retires them
        for _ in range(3):
            cmd("catchup", b"dharafs catchup: finished", 600)
        out, s2 = fsstat(cmd)
        print(out.strip())
        check(s0 and s2 and s2[1] >= D1, f"the {D1} tombstones were retired: {s0} -> {s2}")
        # what is left: the kept files (one block each) plus a little log/config overhead
        check(s2 and s2[0] <= (N1 - D1) + 24, f"only the kept files remain in use: {s0[0] if s0 else '?'} -> {s2[0] if s2 else '?'} blocks (kept {N1 - D1})")
        verify(cmd, expect, "after retirement")
    finally:
        stop(clean=True)

    # crash cycles
    for cyc, delay in enumerate([0.3, 1.0, 2.5]):
        cmd = start()
        try:
            for i in range(N2):
                p = f"/c{cyc}_{i}"
                cmd(f"write {p} a{i}", b"ok", 30)
                cmd(f"write {p} b{i}y", b"ok", 30)
                expect[p] = f"b{i}y"
            for i in range(D2):
                p = f"/c{cyc}_{i}"
                cmd(f"rm {p}", b"ok", 30)
                expect[p] = None
            cmd("catchup", b"zz", 0.1)            # start a pass ...
            time.sleep(delay)                     # ... and cut the power mid-way
        finally:
            stop(clean=False)
        cmd = start()
        try:
            verify(cmd, expect, f"crash cycle {cyc} (kill {delay}s into a pass): after the reboot")
            cmd("catchup", b"dharafs catchup: finished", 600)
            cmd("catchup", b"dharafs catchup: finished", 600)
            verify(cmd, expect, f"crash cycle {cyc}: after two more passes")
        finally:
            stop(clean=False)

    cmd = start()
    try:
        out, s = fsstat(cmd)
        print(out.strip())
        verify(cmd, expect, "after an unclean reboot")
    finally:
        stop(clean=True)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
