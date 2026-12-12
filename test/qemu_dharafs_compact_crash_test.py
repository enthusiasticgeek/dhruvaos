#!/usr/bin/env python3
"""QEMU stress test: unclean resets in the middle of DharaFS compaction.

Writes a set of files (each overwritten several times so compaction has
real work), lets task_e's background compaction start, kills QEMU at a
varying delay into the pass (simulating a watchdog reset / power loss),
reboots on the same card and reads every file back. Every file must read
its LATEST value, and the read path must never have to repair a stale
directory-index entry (`STALE directory-index entry` on the console,
counted in `diagnose` as dharafs_stale_index_repairs).

Usage: python3 test/qemu_dharafs_compact_crash_test.py build/dhruva.elf [cycles]
"""
import os
import re
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402  (boot/cmd helpers)

N_FILES = 24
ROUNDS = 3          # writes per file; the last one is the value that must survive


def main() -> int:
    elf = sys.argv[1]
    cycles = int(sys.argv[2]) if len(sys.argv) > 2 else 4
    sd = os.path.join(tempfile.mkdtemp(prefix="dxcrash_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    expect = {}
    ok = True
    gen = 0
    for cyc in range(cycles):
        q, st = ev.boot(elf, sd)
        cmd = ev.make_cmd(q, st)
        boot_text = st["buf"].decode(errors="replace")
        # 1. everything written so far must read back exactly
        bad = []
        for name, val in expect.items():
            out = cmd(f"cat /{name}", val.encode(), 30)
            if val not in out:
                # other tasks' console output can be spliced into the reply
                # (no line atomicity on the UART yet): read it once more
                out = cmd(f"cat /{name}", val.encode(), 30)
            if val not in out:
                bad.append((name, val, out.strip().splitlines()[-1] if out.strip() else ""))
        diag = cmd("diagnose", b"svc_preempt", 20)
        m = re.search(r"dharafs_stale_index_repairs: (\d+)", diag)
        stale = int(m.group(1)) if m else -1
        stale_lines = [l for l in st["buf"].decode(errors="replace").splitlines() if "STALE directory-index" in l]
        print(f"cycle {cyc}: {len(expect) - len(bad)}/{len(expect)} files correct, stale_repairs={stale}"
              + (f" BAD {bad[:3]}" if bad else "") + (f" STALE {stale_lines[:2]}" if stale_lines else ""), flush=True)
        if bad or stale != 0:
            ok = False
        # 2. new churn: overwrite every file ROUNDS times
        for r in range(ROUNDS):
            gen += 1
            for i in range(N_FILES):
                v = f"c{cyc}r{r}v{gen}x{i}"
                cmd(f"write /f{i} {v}", b"ok\r\n", 60)
                expect[f"f{i}"] = v
        # 3. wait for a compaction pass to start, then kill at a varying point
        mark = len(st["buf"])
        t_end = time.time() + 90
        started = False
        while time.time() < t_end:
            cmd("", b"zz", 1)
            tail = st["buf"][mark:].decode(errors="replace")
            if "DharaFS compact: scan done" in tail or "checkpoint write" in tail:
                started = True
                break
        delay = [0.0, 0.3, 1.0, 2.5][cyc % 4]
        time.sleep(delay)
        q.kill()
        q.wait()
        print(f"  killed {'mid/after compaction' if started else 'before compaction started'} (+{delay}s)", flush=True)
    # final verification boot
    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    # same read rule as every cycle above: one re-read if the reply was spliced
    bad = []
    for n, v in expect.items():
        out = cmd(f"cat /{n}", v.encode(), 30)
        if v not in out:
            out = cmd(f"cat /{n}", v.encode(), 30)
        if v not in out:
            bad.append((n, v, out.strip().splitlines()[-1] if out.strip() else ""))
    diag = cmd("diagnose", b"svc_preempt", 20)
    m = re.search(r"dharafs_stale_index_repairs: (\d+)", diag)
    print(f"final: {len(expect) - len(bad)}/{len(expect)} correct, stale_repairs={m.group(1) if m else '?'}"
          + (f" BAD {bad[:3]}" if bad else ""))
    q.kill()
    ok = ok and not bad and m is not None and m.group(1) == "0"
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
