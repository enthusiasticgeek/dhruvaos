#!/usr/bin/env python3
"""QEMU test: the per-task overrun supervisor (2026-12-27).

scheduling_decision_prelude evicts a supervised task that ran its whole
heartbeat bound without sleeping, for one bound. Two bugs fixed on
2026-12-27, each checked here:
  1 the eviction re-stamped the heartbeat at `now`, so the forced sleep used
    up the next window: the task was evicted again the tick it woke and got
    one tick per bound (`wifi ap selftest` took 602 s in QEMU). Here
    task_custom (bound 17.5 s) spins 45 s by the clock (`fault stuck`):
    fixed, it runs ~17.5 s, sleeps 17.5 s, runs again -> well over 20 s of
    CPU and the spin ends; broken, ~17.5 s of CPU and the spin never ends
    in time.
  2 a task in a timed sleep of its own was evicted too, its deadline
    overwritten with now + bound. `fault nap 25000`: the shell (bound 10 s,
    no lock held -- a lock holder is never evicted) sleeps 25 s in one
    call; broken, it woke at ~20 s and counted an eviction.

Usage: python3 test/qemu_overrun_test.py build/dhruva.elf
"""
import os
import re
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402
from qemu_shared_stress_test import Guest  # noqa: E402
import subprocess  # noqa: E402


def boot(elf, sd):
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()
    return g


def guest_s(g):
    """the guest's own uptime in seconds (`uptime`: up HH:MM:SS.mmm)"""
    out = g.cmd("uptime", "up ", 30)
    m = re.search(r"up (\d+):(\d+):(\d+)\.(\d+)", out)
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) + int(m.group(4)) / 1000.0 if m else None


def wait_guest(g, t_end, wall_cap=900):
    """sleep until the guest's uptime reaches t_end (2026-12-27: wall-clock
    waits broke under -icount, where the guest runs slower than the host
    clock: 60 s of wall time were ~10 s for the guest)"""
    t0 = time.time()
    while time.time() - t0 < wall_cap:
        now = guest_s(g)
        if now is not None and now >= t_end:
            return now
        time.sleep(2)
    return guest_s(g)


def run_ticks(g, slot):
    out = g.cmd("tasks", "storage:", 20)
    m = re.search(rf"^\s*{slot}\s+\S+\s+\d+\s+\d+\s+.*?\s(\d+)\s+\d+\s*$", out, re.M)
    return int(m.group(1)) if m else None, out


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-12:]))
        ok &= bool(cond)

    sd = os.path.join(tempfile.mkdtemp(prefix="overrun_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    g = boot(elf, sd)
    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        # 1: a 45 s spin by the clock in task_custom (slot 6, bound 17.5 s).
        # It shares the CPU with the other priority-3 tasks, so compare CPU
        # BEFORE and AFTER its cooldown: evicted at ~19 s, asleep to ~37 s,
        # then it must run again until the spin ends (~46 s). The old
        # re-stamp evicted it again the tick it woke: a few ticks after.
        g.cmd("fault stuck 45000", "armed", 10)
        t_arm = guest_s(g)
        wait_guest(g, t_arm + 28)
        r_mid, out = run_ticks(g, 6)
        wait_guest(g, t_arm + 60)
        r1, out2 = run_ticks(g, 6)
        after = (r1 - r_mid) / 1000.0 if (r_mid is not None and r1 is not None) else -1
        check(after > 3.0, f"an evicted task runs again after its cooldown: task_custom got {after:.1f} s of CPU "
                           f"after it (the old re-stamp: a few ticks)", out + out2)
        diag = g.cmd("diagnose", "WCET-enforcement evictions", 30) + g.cmd("", "\x00never", 2)
        m = re.search(r"WCET-enforcement evictions \([^)]*\): ([\d/]+)", diag)
        ev = [int(x) for x in m.group(1).split("/")] if m else []
        check(len(ev) >= 7 and ev[6] == 1, f"task_custom evicted exactly once for one 45 s spin (counters {ev}; the old code: 3)", diag)
        # 2: one 25 s sleep in the shell, outside every lock (bound 10 s)
        out = g.cmd("fault nap 25000", "fault nap: asked", 600)
        m = re.search(r"slept (\d+) ms", out)
        slept = int(m.group(1)) if m else -1
        check(slept >= 25000, f"a 25 s shell sleep lasts its length ({slept} ms; the old code woke it at ~20 s)", out)
        diag2 = g.cmd("diagnose", "WCET-enforcement evictions", 30) + g.cmd("", "\x00never", 2)
        m2 = re.search(r"WCET-enforcement evictions \([^)]*\): ([\d/]+)", diag2)
        ev2 = [int(x) for x in m2.group(1).split("/")] if m2 else []
        check(len(ev) >= 6 and len(ev2) >= 6 and ev2[5] == ev[5], f"the sleeping shell was not evicted (shell evictions {ev[5] if ev else '?'} -> {ev2[5] if ev2 else '?'})", diag2)
    finally:
        g.q.kill()
        g.q.wait()
        if os.environ.get("GUESTLOG_LIVE"):
            with open(os.environ["GUESTLOG_LIVE"], "wb") as lf:
                lf.write(g.buf)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
