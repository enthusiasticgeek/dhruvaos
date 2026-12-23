#!/usr/bin/env python3
"""QEMU test: 48 application tasks at once, real-time behaviour kept (2026-12-22).

`app start swarm 48` (kernel/app/examples.vani) fills task slots 16..63 --
every slot DhruvaOS has -- with periodic tasks of one function in three
rate-monotonic bands (priority 1: every 5 ms, priority 2: every 20 ms,
priority 3: every 100 ms; ~36 % of the CPU by design), all released at the
same instant. After RUN_S seconds (default 30):

  - all 48 tasks exist and every one has run close to its expected number
    of releases (none starved -- also the 24 lowest-priority ones)
  - deadline misses and response times are reported, not judged: under
    emulation one interrupt costs up to ~1.4 ms of wall time and the
    host's load shows through. The real board is the timing reference.
  - the console (the shell, below band 1 and 2 in priority) still answers
  - a 49th application task is refused cleanly ("no free task slot"), the
    system keeps running
  - hrtimer slot exhaustion is reported (48 sleepers > 16 precise slots):
    the fallback is counted, never silent
  - no fault in the guest log

Usage: python3 test/qemu_many_tasks_test.py build/dhruva.elf
"""
import os
import re
import sys
import tempfile
import shutil
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
from qemu_shared_stress_test import Guest  # noqa: E402
from qemu_netfuzz_test import FAULTS  # noqa: E402

RUN_S = int(os.environ.get("RUN_S", "30"))
BAND = re.compile(r"band (\d) \(priority \d, every (\d+) ms, (\d+) us work\): (\d+) tasks, releases (\d+) \(fewest per task (\d+)\), "
                  r"deadline misses (\d+), worst wake-up late (\d+) us, worst response (\d+) us")


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("   ", "\n    ".join(str(detail).strip().splitlines()[-16:]))
        ok &= bool(cond)

    tmp = tempfile.mkdtemp(prefix="many_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    g = Guest(elf, sd)
    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        out = g.cmd("app start swarm 48", "app: swarm", 30)
        m = re.search(r"swarm started -- (\d+) of 48 tasks \(slots (\d+)\.\.(\d+)\)", out)
        check(m is not None and m.group(1) == "48", "48 application tasks created" + (f" (slots {m.group(2)}..{m.group(3)})" if m else ""), out)
        worst_echo = 0.0
        t_end = time.time() + RUN_S
        k = 0
        while time.time() < t_end:
            t0 = time.time()
            g.cmd(f"echo ping{k}", f"ping{k}\n", 10)
            worst_echo = max(worst_echo, time.time() - t0 - 0.3)
            k += 1
            time.sleep(2)
        check(worst_echo < 2.0, f"the console answered throughout (slowest echo {worst_echo:.2f} s)")
        out = g.cmd("app", "sleeps at tick resolution", 20)
        bands = {int(b.group(1)): b for b in BAND.finditer(out)}
        check(len(bands) == 3, "`app` reports all three bands", out[-1200:])
        for b, row in sorted(bands.items()):
            period_ms, cnt, fewest, miss, resp = int(row.group(2)), int(row.group(4)), int(row.group(6)), int(row.group(7)), int(row.group(9))
            expect = RUN_S * 1000 // period_ms
            print(f"    band {b}: {cnt} tasks, fewest releases {fewest} of ~{expect}, misses {miss}, worst response {resp} us, worst late {row.group(8)} us")
            check(fewest >= expect // 2, f"band {b}: every task ran (fewest {fewest} releases, ~{expect} expected) -- none starved")
            # QEMU: one interrupt costs up to ~1.4 ms of wall time under
            # emulation (`latency show`) and the host's load shows through,
            # so deadlines are reported here and verified on the real board
            # (test/realhw ... swarm); QEMU checks that nothing starves
            print(f"    band {b}: deadline misses {miss} (QEMU timing: informational; the board is the reference)")
        if 1 in bands:
            print(f"    band 1: worst response {bands[1].group(9)} us (5 ms period; QEMU, informational)")
        mm = re.search(r"sleeps at tick resolution \(all 16 slots busy\) (\d+)", out)
        check(mm is not None, f"hrtimer slot exhaustion is reported ({mm.group(1) if mm else '?'} tick-resolution sleeps with 48 sleepers)", out[-600:])
        out = g.cmd("app start bank", "app:", 20)
        check("no free task slot" in out, "a 49th task is refused cleanly (all 64 slots in use)", out)
        out = g.cmd("echo still-alive", "still-alive\n", 10)
        check("still-alive" in out, "the system keeps running after the refusal")
        f = [x for x in FAULTS if x in g.since(0)]
        check(not f, f"no fault in the guest log ({', '.join(f) if f else 'none'})", g.since(0)[-1500:] if f else "")
    finally:
        g.stop()
        shutil.rmtree(tmp, ignore_errors=True)
    print("many tasks:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
